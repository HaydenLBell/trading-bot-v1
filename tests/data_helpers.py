"""Builders for synthetic, offline price data on real LSE trading days."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from tradebot.data.calendar import sessions
from tradebot.data.source import RawHistory, empty_event_series

START = dt.date(2024, 1, 2)


def session_index(count: int, start: dt.date = START) -> pd.DatetimeIndex:
    dates = sessions("XLON", start, start + dt.timedelta(days=count * 2 + 10))
    return dates[:count]


def make_prices(count: int = 40, base: float = 100.0, seed: int = 1) -> pd.DataFrame:
    """A gentle random walk with consistent OHLC, in whatever unit ``base`` is in."""
    rng = np.random.default_rng(seed)
    returns = rng.normal(0.0, 0.005, count)
    closes = base * np.cumprod(1.0 + returns)
    opens = np.concatenate([[base], closes[:-1]])
    highs = np.maximum(opens, closes) * 1.002
    lows = np.minimum(opens, closes) * 0.998
    frame = pd.DataFrame(
        {
            "open": opens.round(4),
            "high": highs.round(4),
            "low": lows.round(4),
            "close": closes.round(4),
            "volume": np.full(count, 1000.0),
        },
        index=session_index(count),
    )
    frame.index.name = "date"
    return frame


def dividends_on(prices: pd.DataFrame, positions: list[int], amount: float) -> pd.Series:
    series = pd.Series(amount, index=prices.index[positions], dtype="float64", name="amount")
    series.index.name = "date"
    return series


def raw_history(
    prices: pd.DataFrame,
    currency: str = "GBP",
    dividends: pd.Series | None = None,
    ticker: str = "TEST.L",
) -> RawHistory:
    return RawHistory(
        ticker=ticker,
        currency=currency,
        prices=prices,
        dividends=empty_event_series() if dividends is None else dividends,
        splits=empty_event_series(),
    )
