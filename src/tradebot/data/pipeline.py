"""Fetch → convert units → clean → cache, for one instrument at a time."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pandas as pd

from tradebot.config import InstrumentConfig
from tradebot.data.calendar import sessions
from tradebot.data.source import DataSource, RawHistory
from tradebot.data.store import BarStore
from tradebot.data.validate import CleanResult, clean_history, to_pounds
from tradebot.domain import Bar


def clean_raw(
    instrument: InstrumentConfig,
    raw: RawHistory,
    calendar_name: str,
    max_abs_daily_return: float,
) -> CleanResult:
    """Convert a raw download to pounds and clean it against the exchange calendar."""
    prices, dividends = to_pounds(raw, instrument.quote_unit)
    session_dates = None
    if not prices.empty:
        first = prices.index.min().date()
        last = prices.index.max().date()
        session_dates = sessions(calendar_name, first, last)
    return clean_history(
        instrument.symbol, prices, dividends, raw.splits, session_dates, max_abs_daily_return
    )


def update_instrument(
    instrument: InstrumentConfig,
    source: DataSource,
    store: BarStore,
    start: dt.date,
    end: dt.date | None,
    calendar_name: str,
    max_abs_daily_return: float,
) -> CleanResult:
    """Download, cache the raw copy, clean, and cache the clean copy."""
    raw = source.fetch(instrument.yahoo_ticker, start, end)
    now = dt.datetime.now(dt.UTC)
    store.save_raw(instrument.symbol, raw, source.name, now)
    result = clean_raw(instrument, raw, calendar_name, max_abs_daily_return)
    store.save_clean(result, now)
    return result


def reclean_instrument(
    instrument: InstrumentConfig,
    store: BarStore,
    calendar_name: str,
    max_abs_daily_return: float,
) -> CleanResult:
    """Re-run cleaning on the cached raw download, without using the network."""
    raw, _meta = store.load_raw(instrument.symbol)
    result = clean_raw(instrument, raw, calendar_name, max_abs_daily_return)
    store.save_clean(result, dt.datetime.now(dt.UTC))
    return result


def _to_decimal(value: float) -> Decimal:
    # str() of an already-rounded float gives its shortest exact form, e.g. 7.455 -> "7.455"
    return Decimal(str(value))


def to_bars(symbol: str, prices: pd.DataFrame) -> list[Bar]:
    """Convert cleaned prices into ``Bar`` objects with exact ``Decimal`` prices."""
    bars = []
    for date, row in prices.iterrows():
        bars.append(
            Bar(
                symbol=symbol,
                date=pd.Timestamp(date).date(),  # type: ignore[arg-type]
                open=_to_decimal(row["open"]),
                high=_to_decimal(row["high"]),
                low=_to_decimal(row["low"]),
                close=_to_decimal(row["close"]),
                volume=int(row["volume"]),
            )
        )
    return bars
