"""Clean and validate daily price data. Every change is recorded as a ``DataIssue``.

What each action means:
- FIXED: the value was corrected (for example a price 100x too large because
  Yahoo mixed up pence and pounds). The original is still in the raw cache.
- DROPPED: the row could not be trusted and was removed.
- FLAGGED: the row is kept, but ``flagged`` is True. The risk manager blocks
  new entries on flagged bars until a human has looked.
- WARNING: worth knowing, nothing changed (for example a missing trading day).

All prices leave this module in pounds (GBP), rounded to 4 decimal places
(0.01p), which is finer than any LSE ETF's tick size.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

import pandas as pd

from tradebot.config import QuoteUnit
from tradebot.data.source import BAR_COLUMNS, PRICE_COLUMNS, RawHistory
from tradebot.errors import DataError

PRICE_DECIMALS = 4
DIVIDEND_DECIMALS = 6

# Validation thresholds. These are data-quality settings, not trading parameters.
UNIT_GLITCH_RATIO = (90.0, 110.0)  # a price this many times the local median is a unit mix-up
UNIT_REFERENCE_WINDOW = 11  # bars in the centred rolling median used as the reference price
OHLC_TOLERANCE = 0.005  # high/low inconsistencies smaller than 0.5% are rounding; clamp them
# A zero-volume bar further than this from real trades on both sides is not a real
# price. In real EQQQ data the stray bars sit 51-66% away (dollar prices mixed into
# the sterling series) and every genuine bar is within 5%, so 20% is in the empty gap.
STRAY_PRICE_MAX_DEVIATION = 0.20
# A single dividend as a fraction of the share price. Broad equity ETFs pay
# roughly 0.1%-2.5% per payment. Only values that cannot be real are "fixed";
# anything in between is kept and flagged for a human, rather than guessed at.
DIVIDEND_PLAUSIBLE = (0.0002, 0.05)
DIVIDEND_TOO_LARGE_ABOVE = 0.15  # no broad ETF pays 15%+ of its price at once: pence error
DIVIDEND_TOO_SMALL_BELOW = 0.00002  # under 0.002% of the price: pounds-vs-pence the other way


class IssueAction(StrEnum):
    FIXED = "FIXED"
    DROPPED = "DROPPED"
    FLAGGED = "FLAGGED"
    WARNING = "WARNING"


class IssueKind(StrEnum):
    DUPLICATE_DATE = "DUPLICATE_DATE"
    MISSING_VALUE = "MISSING_VALUE"
    NON_POSITIVE_PRICE = "NON_POSITIVE_PRICE"
    NON_SESSION_DATE = "NON_SESSION_DATE"
    UNIT_GLITCH = "UNIT_GLITCH"
    STRAY_PRICE = "STRAY_PRICE"
    INCONSISTENT_OHLC = "INCONSISTENT_OHLC"
    LARGE_MOVE = "LARGE_MOVE"
    ZERO_VOLUME = "ZERO_VOLUME"
    MISSING_SESSION = "MISSING_SESSION"
    DIVIDEND_UNIT = "DIVIDEND_UNIT"
    SUSPICIOUS_DIVIDEND = "SUSPICIOUS_DIVIDEND"
    SPLIT = "SPLIT"


@dataclass(frozen=True)
class DataIssue:
    symbol: str
    date: dt.date
    kind: IssueKind
    action: IssueAction
    detail: str


@dataclass
class CleanResult:
    """Cleaned history for one instrument.

    ``prices`` has ``BAR_COLUMNS`` plus a boolean ``flagged`` column, in pounds.
    """

    symbol: str
    prices: pd.DataFrame
    dividends: pd.Series
    issues: list[DataIssue] = field(default_factory=list)

    def count(self, action: IssueAction) -> int:
        return sum(1 for issue in self.issues if issue.action is action)

    def counts_by_kind(self) -> Counter[tuple[IssueAction, IssueKind]]:
        return Counter((issue.action, issue.kind) for issue in self.issues)


def to_pounds(raw: RawHistory, expected: QuoteUnit) -> tuple[pd.DataFrame, pd.Series]:
    """Check the reported currency against the config and convert pence to pounds.

    A mismatch is an error, not something to guess about: it means the config's
    ``quote_unit`` for this instrument is wrong and needs fixing by hand.
    """
    if raw.currency != expected.value:
        raise DataError(
            raw.ticker
            + " is quoted in "
            + raw.currency
            + " but the config says "
            + expected.value
            + ": fix quote_unit for this instrument"
        )
    prices = raw.prices.copy()
    dividends = raw.dividends.copy()
    if expected is QuoteUnit.GBX:
        for column in PRICE_COLUMNS:
            prices[column] = prices[column] / 100.0
        dividends = dividends / 100.0
    return prices, dividends


def clean_history(
    symbol: str,
    prices: pd.DataFrame,
    dividends: pd.Series,
    splits: pd.Series,
    session_dates: pd.DatetimeIndex | None,
    max_abs_daily_return: float,
) -> CleanResult:
    """Clean one instrument's history (already in pounds). Returns data plus every issue found."""
    issues: list[DataIssue] = []
    frame = prices.sort_index().copy()
    # A plain date index: calendar frequency tags don't survive the cache and aren't needed.
    frame.index = pd.DatetimeIndex(frame.index.to_numpy(), name="date")

    frame = _drop_duplicates(symbol, frame, issues)
    frame = _drop_missing(symbol, frame, issues)
    frame = _drop_non_positive(symbol, frame, issues)
    if session_dates is not None:
        frame = _drop_non_sessions(symbol, frame, session_dates, issues)
    frame = _fix_unit_glitches(symbol, frame, issues)
    frame = _drop_stray_prices(symbol, frame, issues)
    frame = _fix_inconsistent_ohlc(symbol, frame, issues)

    for column in PRICE_COLUMNS:
        frame[column] = frame[column].round(PRICE_DECIMALS)
    frame["volume"] = frame["volume"].round().astype("int64")

    frame["flagged"] = False
    _flag_large_moves(symbol, frame, max_abs_daily_return, issues)
    _warn_zero_volume(symbol, frame, issues)
    if session_dates is not None:
        _warn_missing_sessions(symbol, frame, session_dates, issues)

    clean_dividends = _check_dividends(symbol, frame, dividends, issues)
    for date, ratio in splits.items():
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.SPLIT,
                IssueAction.WARNING,
                "split ratio " + str(ratio) + ": Yahoo split-adjusts earlier prices; check them",
            )
        )

    issues.sort(key=lambda issue: (issue.date, issue.kind.value))
    return CleanResult(symbol, frame[[*BAR_COLUMNS, "flagged"]], clean_dividends, issues)


# --- individual steps -------------------------------------------------------


def _issue(
    symbol: str, date: object, kind: IssueKind, action: IssueAction, detail: str
) -> DataIssue:
    return DataIssue(symbol, pd.Timestamp(date).date(), kind, action, detail)  # type: ignore[arg-type]


def _drop_duplicates(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> pd.DataFrame:
    duplicated = frame.index.duplicated(keep="first")
    for date in frame.index[duplicated]:
        issues.append(
            _issue(symbol, date, IssueKind.DUPLICATE_DATE, IssueAction.DROPPED, "kept first row")
        )
    return frame[~duplicated]


def _drop_missing(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> pd.DataFrame:
    missing_price = frame[list(PRICE_COLUMNS)].isna().any(axis=1)
    for date in frame.index[missing_price]:
        issues.append(
            _issue(symbol, date, IssueKind.MISSING_VALUE, IssueAction.DROPPED, "missing price")
        )
    frame = frame[~missing_price].copy()
    missing_volume = frame["volume"].isna()
    for date in frame.index[missing_volume]:
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.MISSING_VALUE,
                IssueAction.WARNING,
                "missing volume set to 0",
            )
        )
    frame["volume"] = frame["volume"].fillna(0.0)
    return frame


def _drop_non_positive(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> pd.DataFrame:
    bad = (frame[list(PRICE_COLUMNS)] <= 0).any(axis=1)
    for date in frame.index[bad]:
        issues.append(
            _issue(symbol, date, IssueKind.NON_POSITIVE_PRICE, IssueAction.DROPPED, "price <= 0")
        )
    return frame[~bad]


def _drop_non_sessions(
    symbol: str, frame: pd.DataFrame, session_dates: pd.DatetimeIndex, issues: list[DataIssue]
) -> pd.DataFrame:
    outside = ~frame.index.isin(session_dates)
    for date in frame.index[outside]:
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.NON_SESSION_DATE,
                IssueAction.DROPPED,
                "not a trading day on the exchange calendar",
            )
        )
    return frame[~outside]


def _fix_unit_glitches(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> pd.DataFrame:
    """Fix isolated prices that are 100x off (a pence/pounds mix-up in the source).

    Each price is compared with a centred rolling median of closes. A median is
    used because it ignores a few bad values. A long run in the wrong unit can
    shift the median too, so it is not fixed here; it shows up as a huge
    LARGE_MOVE at its boundary instead, and gets flagged for a human.
    """
    if len(frame) < 3:
        return frame
    reference = frame["close"].rolling(UNIT_REFERENCE_WINDOW, center=True, min_periods=3).median()
    low, high = UNIT_GLITCH_RATIO
    frame = frame.copy()
    for column in PRICE_COLUMNS:
        ratio = frame[column] / reference
        too_big = ratio.between(low, high)
        too_small = ratio.between(1.0 / high, 1.0 / low)
        for date in frame.index[too_big]:
            issues.append(
                _issue(
                    symbol,
                    date,
                    IssueKind.UNIT_GLITCH,
                    IssueAction.FIXED,
                    column + " was 100x too large; divided by 100",
                )
            )
        for date in frame.index[too_small]:
            issues.append(
                _issue(
                    symbol,
                    date,
                    IssueKind.UNIT_GLITCH,
                    IssueAction.FIXED,
                    column + " was 100x too small; multiplied by 100",
                )
            )
        frame.loc[too_big, column] = frame.loc[too_big, column] / 100.0
        frame.loc[too_small, column] = frame.loc[too_small, column] * 100.0
    return frame


def _drop_stray_prices(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> pd.DataFrame:
    """Drop zero-volume bars whose price disagrees with real trades on both sides.

    A bar with no volume is not evidence that anything traded at that price. If it
    is also far from the last real trade before it AND the next real trade after it,
    it came from somewhere else (in EQQQ's case, dollar prices from another listing).
    Comparing with traded bars rather than with neighbouring bars means a long run
    of stray prices is caught in full, not just at its first and last day.

    Dropped rather than converted: we have no reliable exchange rate for those
    dates, and a gap is honest where a guessed price is not.
    """
    if frame.empty:
        return frame
    traded = frame["volume"] > 0
    traded_close = frame["close"].where(traded)
    last_trade_before = traded_close.ffill().shift(1)
    next_trade_after = traded_close.bfill().shift(-1)
    away_from_before = (frame["close"] / last_trade_before - 1.0).abs()
    away_from_after = (frame["close"] / next_trade_after - 1.0).abs()
    # The smaller of the two: the bar must disagree with BOTH sides to be stray.
    # A side with no traded bar (start or end of the data) is ignored.
    closest = pd.concat([away_from_before, away_from_after], axis=1).min(axis=1)
    stray = ~traded & (closest > STRAY_PRICE_MAX_DEVIATION)

    for date in frame.index[stray]:
        reference = last_trade_before.loc[date]
        if pd.isna(reference):
            reference = next_trade_after.loc[date]
        ratio = frame.loc[date, "close"] / reference
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.STRAY_PRICE,
                IssueAction.DROPPED,
                "no volume and close is "
                + str(round(ratio, 2))
                + "x the nearest real trade; not a genuine price",
            )
        )
    return frame[~stray]


def _fix_inconsistent_ohlc(
    symbol: str, frame: pd.DataFrame, issues: list[DataIssue]
) -> pd.DataFrame:
    """Require low <= open, close <= high. Clamp tiny violations, drop big ones."""
    frame = frame.copy()
    top = frame[["open", "close"]].max(axis=1)
    bottom = frame[["open", "close"]].min(axis=1)
    high_gap = ((top - frame["high"]) / top).clip(lower=0.0)
    low_gap = ((frame["low"] - bottom) / bottom).clip(lower=0.0)
    gap = pd.concat([high_gap, low_gap], axis=1).max(axis=1)

    clamp = (gap > 0) & (gap <= OHLC_TOLERANCE)
    drop = gap > OHLC_TOLERANCE
    for date in frame.index[clamp]:
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.INCONSISTENT_OHLC,
                IssueAction.FIXED,
                "high/low slightly inside open/close; widened to contain them",
            )
        )
    for date in frame.index[drop]:
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.INCONSISTENT_OHLC,
                IssueAction.DROPPED,
                "high/low contradict open/close by more than 0.5%",
            )
        )
    frame.loc[clamp, "high"] = pd.concat([frame["high"], top], axis=1).max(axis=1)[clamp]
    frame.loc[clamp, "low"] = pd.concat([frame["low"], bottom], axis=1).min(axis=1)[clamp]
    return frame[~drop]


def _flag_large_moves(
    symbol: str, frame: pd.DataFrame, max_abs_daily_return: float, issues: list[DataIssue]
) -> None:
    returns = frame["close"].pct_change()
    large = returns.abs() > max_abs_daily_return
    for date in frame.index[large]:
        move = returns.loc[date]
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.LARGE_MOVE,
                IssueAction.FLAGGED,
                "close moved " + str(round(move * 100, 1)) + "% in one day",
            )
        )
    frame.loc[large, "flagged"] = True


def _warn_zero_volume(symbol: str, frame: pd.DataFrame, issues: list[DataIssue]) -> None:
    for date in frame.index[frame["volume"] == 0]:
        issues.append(
            _issue(symbol, date, IssueKind.ZERO_VOLUME, IssueAction.WARNING, "volume is 0")
        )


def _warn_missing_sessions(
    symbol: str, frame: pd.DataFrame, session_dates: pd.DatetimeIndex, issues: list[DataIssue]
) -> None:
    if frame.empty:
        return
    expected = session_dates[(session_dates >= frame.index[0]) & (session_dates <= frame.index[-1])]
    for date in expected.difference(frame.index):
        issues.append(
            _issue(
                symbol,
                date,
                IssueKind.MISSING_SESSION,
                IssueAction.WARNING,
                "exchange was open but there is no bar",
            )
        )


def _check_dividends(
    symbol: str, frame: pd.DataFrame, dividends: pd.Series, issues: list[DataIssue]
) -> pd.Series:
    """Check each dividend against the price; fix clear 100x unit errors, flag the rest."""
    low, high = DIVIDEND_PLAUSIBLE
    checked: dict[pd.Timestamp, float] = {}
    ordered = dividends.sort_index()
    closes = frame["close"].to_numpy(dtype="float64")
    for when, amount in zip(
        pd.DatetimeIndex(ordered.index), ordered.to_numpy(dtype="float64"), strict=True
    ):
        # The last close on or before the ex-date (no future prices used).
        position = int(frame.index.searchsorted(when, side="right")) - 1
        price = float("nan") if position < 0 else float(closes[position])
        value = float(amount)
        if pd.isna(price):
            issues.append(
                _issue(
                    symbol,
                    when,
                    IssueKind.SUSPICIOUS_DIVIDEND,
                    IssueAction.WARNING,
                    "dividend before the first price bar",
                )
            )
        else:
            fraction = value / price
            if low <= fraction <= high:
                pass
            elif fraction > DIVIDEND_TOO_LARGE_ABOVE and low <= fraction / 100.0 <= high:
                value = value / 100.0
                issues.append(
                    _issue(
                        symbol,
                        when,
                        IssueKind.DIVIDEND_UNIT,
                        IssueAction.FIXED,
                        "dividend was 100x too large; divided by 100",
                    )
                )
            elif fraction < DIVIDEND_TOO_SMALL_BELOW and low <= fraction * 100.0 <= high:
                value = value * 100.0
                issues.append(
                    _issue(
                        symbol,
                        when,
                        IssueKind.DIVIDEND_UNIT,
                        IssueAction.FIXED,
                        "dividend was 100x too small; multiplied by 100",
                    )
                )
            else:
                issues.append(
                    _issue(
                        symbol,
                        when,
                        IssueKind.SUSPICIOUS_DIVIDEND,
                        IssueAction.FLAGGED,
                        "dividend is "
                        + str(round(fraction * 100, 3))
                        + "% of the price; kept, please check",
                    )
                )
        checked[when] = round(value, DIVIDEND_DECIMALS)
    result = pd.Series(checked, dtype="float64", name="amount")
    result.index = pd.DatetimeIndex(result.index, name="date")
    return result
