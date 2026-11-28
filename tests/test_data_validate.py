"""Cleaning must fix only what is clearly wrong, record everything, and flag what it can't judge."""

from __future__ import annotations

import pandas as pd
import pytest

from tradebot.config import QuoteUnit
from tradebot.data.calendar import sessions
from tradebot.data.source import empty_event_series
from tradebot.data.validate import (
    CleanResult,
    IssueAction,
    IssueKind,
    clean_history,
    to_pounds,
)
from tradebot.errors import DataError

from .data_helpers import dividends_on, make_prices, raw_history

MAX_MOVE = 0.15


def clean(prices: pd.DataFrame, dividends: pd.Series | None = None) -> CleanResult:
    session_dates = sessions("XLON", prices.index.min().date(), prices.index.max().date())
    return clean_history(
        "TEST",
        prices,
        empty_event_series() if dividends is None else dividends,
        empty_event_series(),
        session_dates,
        MAX_MOVE,
    )


def kinds(result: CleanResult, action: IssueAction) -> list[IssueKind]:
    return [issue.kind for issue in result.issues if issue.action is action]


def test_clean_data_passes_untouched() -> None:
    prices = make_prices()
    result = clean(prices)
    assert result.issues == []
    assert not result.prices["flagged"].any()
    pd.testing.assert_frame_equal(
        result.prices[["open", "high", "low", "close"]],
        prices[["open", "high", "low", "close"]],
        check_freq=False,
    )


class TestUnits:
    def test_pence_converted_to_pounds(self) -> None:
        prices = make_prices(base=745.5)
        dividends = dividends_on(prices, [5], 7.2)
        converted, divs = to_pounds(raw_history(prices, "GBp", dividends), QuoteUnit.GBX)
        assert converted["close"].iloc[0] == pytest.approx(prices["close"].iloc[0] / 100)
        assert divs.iloc[0] == pytest.approx(0.072)

    def test_pounds_left_alone(self) -> None:
        prices = make_prices(base=90.0)
        converted, _ = to_pounds(raw_history(prices, "GBP"), QuoteUnit.GBP)
        pd.testing.assert_frame_equal(converted, prices)

    @pytest.mark.parametrize(
        ("reported", "expected"), [("GBp", QuoteUnit.GBP), ("USD", QuoteUnit.GBP)]
    )
    def test_currency_mismatch_is_an_error(self, reported: str, expected: QuoteUnit) -> None:
        with pytest.raises(DataError, match="fix quote_unit"):
            to_pounds(raw_history(make_prices(), reported), expected)


class TestUnitGlitches:
    def test_single_close_100x_too_large_is_fixed(self) -> None:
        prices = make_prices()
        original = prices["close"].iloc[20]
        prices.iloc[20, prices.columns.get_loc("close")] = original * 100
        prices.iloc[20, prices.columns.get_loc("high")] = original * 100 * 1.001
        result = clean(prices)
        assert result.prices["close"].iloc[20] == pytest.approx(original, abs=1e-4)
        assert IssueKind.UNIT_GLITCH in kinds(result, IssueAction.FIXED)
        assert not result.prices["flagged"].any()  # fixed, so no false LARGE_MOVE

    def test_single_field_100x_too_small_is_fixed(self) -> None:
        prices = make_prices()
        original = prices["low"].iloc[10]
        prices.iloc[10, prices.columns.get_loc("low")] = original / 100
        result = clean(prices)
        assert result.prices["low"].iloc[10] == pytest.approx(original, abs=1e-4)

    def test_long_run_in_wrong_unit_is_flagged_not_guessed(self) -> None:
        prices = make_prices(count=40)
        for column in ("open", "high", "low", "close"):
            prices.iloc[:20, prices.columns.get_loc(column)] *= 100  # first half in pence
        result = clean(prices)
        assert IssueKind.LARGE_MOVE in kinds(result, IssueAction.FLAGGED)
        assert result.prices["flagged"].sum() >= 1


def plant_stray_run(prices: pd.DataFrame, first: int, last: int, ratio: float) -> None:
    """Overwrite rows first..last with the pattern seen in real EQQQ data:
    open = high = low = close, zero volume, about 1.5x the real price."""
    real = prices["close"].iloc[first - 1]
    for row in range(first, last + 1):
        for column in ("open", "high", "low", "close"):
            prices.iloc[row, prices.columns.get_loc(column)] = round(real * ratio, 4)
        prices.iloc[row, prices.columns.get_loc("volume")] = 0.0


class TestStrayPrices:
    """Modelled on EQQQ: dollar prices (about 1.5x) mixed into the sterling series."""

    def test_long_run_is_dropped_in_full(self) -> None:
        prices = make_prices(count=60)
        plant_stray_run(prices, 20, 37, 1.536)  # 18 bars, like 5-28 March 2013
        result = clean(prices)
        assert not result.prices.index.isin(prices.index[20:38]).any()
        assert kinds(result, IssueAction.DROPPED) == [IssueKind.STRAY_PRICE] * 18
        assert not result.prices["flagged"].any()  # no false LARGE_MOVE at either edge

    def test_single_day_is_dropped(self) -> None:
        prices = make_prices()
        plant_stray_run(prices, 15, 15, 1.53)  # like 22 July 2013
        result = clean(prices)
        assert prices.index[15] not in result.prices.index
        assert kinds(result, IssueAction.DROPPED) == [IssueKind.STRAY_PRICE]

    def test_detail_reports_the_ratio(self) -> None:
        prices = make_prices()
        plant_stray_run(prices, 15, 15, 1.53)
        detail = next(i.detail for i in clean(prices).issues if i.kind is IssueKind.STRAY_PRICE)
        assert "1.53x" in detail

    def test_run_at_the_start_of_the_data_is_dropped(self) -> None:
        prices = make_prices()
        real = prices["close"].iloc[3]
        for row in range(3):
            for column in ("open", "high", "low", "close"):
                prices.iloc[row, prices.columns.get_loc(column)] = round(real * 1.6, 4)
            prices.iloc[row, prices.columns.get_loc("volume")] = 0.0
        result = clean(prices)
        assert kinds(result, IssueAction.DROPPED) == [IssueKind.STRAY_PRICE] * 3

    def test_genuine_no_trade_day_is_kept(self) -> None:
        """Zero volume at yesterday's price is normal (nobody traded). Keep it."""
        prices = make_prices()
        plant_stray_run(prices, 10, 10, 1.0)
        result = clean(prices)
        assert prices.index[10] in result.prices.index
        assert kinds(result, IssueAction.WARNING) == [IssueKind.ZERO_VOLUME]

    def test_traded_big_move_is_flagged_not_dropped(self) -> None:
        """A large move on a day with real volume might be genuine: flag, don't drop."""
        prices = make_prices()
        for column in ("open", "high", "low", "close"):
            prices.iloc[25:, prices.columns.get_loc(column)] *= 1.5
        result = clean(prices)
        assert len(result.prices) == len(prices)
        assert kinds(result, IssueAction.FLAGGED) == [IssueKind.LARGE_MOVE]


class TestBadRows:
    def test_duplicate_dates_keep_first(self) -> None:
        prices = make_prices()
        duplicated = pd.concat([prices, prices.iloc[[5]]])
        result = clean(duplicated)
        assert len(result.prices) == len(prices)
        assert kinds(result, IssueAction.DROPPED) == [IssueKind.DUPLICATE_DATE]

    def test_missing_price_row_dropped(self) -> None:
        prices = make_prices()
        prices.iloc[7, prices.columns.get_loc("close")] = float("nan")
        result = clean(prices)
        assert prices.index[7] not in result.prices.index
        assert IssueKind.MISSING_VALUE in kinds(result, IssueAction.DROPPED)
        # the dropped day now shows up as a missing session
        assert IssueKind.MISSING_SESSION in kinds(result, IssueAction.WARNING)

    def test_non_positive_price_dropped(self) -> None:
        prices = make_prices()
        prices.iloc[3, prices.columns.get_loc("open")] = 0.0
        result = clean(prices)
        assert IssueKind.NON_POSITIVE_PRICE in kinds(result, IssueAction.DROPPED)

    def test_tiny_ohlc_inconsistency_is_clamped(self) -> None:
        prices = make_prices()
        close = prices["close"].iloc[12]
        prices.iloc[12, prices.columns.get_loc("high")] = close * 0.999  # 0.1% below close
        result = clean(prices)
        row = result.prices.iloc[12]
        assert row["high"] >= max(row["open"], row["close"])
        assert IssueKind.INCONSISTENT_OHLC in kinds(result, IssueAction.FIXED)

    def test_large_ohlc_inconsistency_is_dropped(self) -> None:
        prices = make_prices()
        close = prices["close"].iloc[12]
        prices.iloc[12, prices.columns.get_loc("high")] = close * 0.95
        result = clean(prices)
        assert prices.index[12] not in result.prices.index
        assert IssueKind.INCONSISTENT_OHLC in kinds(result, IssueAction.DROPPED)

    def test_weekend_row_dropped(self) -> None:
        prices = make_prices()
        saturday = pd.Timestamp("2024-01-06")
        extra = prices.iloc[[3]].copy()
        extra.index = pd.DatetimeIndex([saturday], name="date")
        result = clean(pd.concat([prices, extra]))
        assert saturday not in result.prices.index
        assert IssueKind.NON_SESSION_DATE in kinds(result, IssueAction.DROPPED)


class TestFlagsAndWarnings:
    def test_large_move_is_flagged_and_kept(self) -> None:
        prices = make_prices()
        for column in ("open", "high", "low", "close"):
            prices.iloc[25:, prices.columns.get_loc(column)] *= 0.75  # a genuine-looking crash
        result = clean(prices)
        assert bool(result.prices["flagged"].iloc[25])
        assert result.prices["flagged"].sum() == 1
        assert kinds(result, IssueAction.FLAGGED) == [IssueKind.LARGE_MOVE]

    def test_zero_volume_is_a_warning_only(self) -> None:
        prices = make_prices()
        prices.iloc[4, prices.columns.get_loc("volume")] = 0
        result = clean(prices)
        assert kinds(result, IssueAction.WARNING) == [IssueKind.ZERO_VOLUME]
        assert not result.prices["flagged"].any()

    def test_prices_rounded_to_four_places(self) -> None:
        prices = make_prices()
        prices.iloc[2, prices.columns.get_loc("close")] += 0.0000123
        result = clean(prices)
        assert result.prices["close"].iloc[2] == round(result.prices["close"].iloc[2], 4)


class TestDividends:
    def test_plausible_dividend_kept(self) -> None:
        prices = make_prices()
        result = clean(prices, dividends_on(prices, [10], 0.30))  # 0.3% of ~100
        assert result.dividends.iloc[0] == pytest.approx(0.30)
        assert result.issues == []

    def test_dividend_100x_too_large_is_fixed(self) -> None:
        prices = make_prices()
        result = clean(prices, dividends_on(prices, [10], 30.0))  # 30% of the price: pence
        assert result.dividends.iloc[0] == pytest.approx(0.30)
        assert kinds(result, IssueAction.FIXED) == [IssueKind.DIVIDEND_UNIT]

    def test_dividend_100x_too_small_is_fixed(self) -> None:
        prices = make_prices()
        result = clean(prices, dividends_on(prices, [10], 0.001))  # 0.001%: pounds read as pence
        assert result.dividends.iloc[0] == pytest.approx(0.1)
        assert kinds(result, IssueAction.FIXED) == [IssueKind.DIVIDEND_UNIT]

    @pytest.mark.parametrize("amount", [8.0, 0.01])  # 8% and 0.01%: could be real, could be not
    def test_ambiguous_dividend_is_flagged_not_guessed(self, amount: float) -> None:
        prices = make_prices()
        result = clean(prices, dividends_on(prices, [10], amount))
        assert result.dividends.iloc[0] == pytest.approx(amount)
        assert kinds(result, IssueAction.FLAGGED) == [IssueKind.SUSPICIOUS_DIVIDEND]

    def test_absurd_dividend_is_flagged_and_kept(self) -> None:
        prices = make_prices()
        result = clean(prices, dividends_on(prices, [10], 12.0))  # 12%: neither unit fits
        assert result.dividends.iloc[0] == pytest.approx(12.0)
        assert kinds(result, IssueAction.FLAGGED) == [IssueKind.SUSPICIOUS_DIVIDEND]
