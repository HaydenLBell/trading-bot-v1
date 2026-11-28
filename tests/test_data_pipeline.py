"""Pipeline, cache and Yahoo normalisation, all offline."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from tradebot.cli import run_fetch
from tradebot.config import Config, InstrumentConfig, QuoteUnit
from tradebot.data.pipeline import reclean_instrument, to_bars, update_instrument
from tradebot.data.source import RawHistory
from tradebot.data.store import BarStore
from tradebot.data.validate import IssueAction
from tradebot.data.yahoo import normalise_yahoo_frame
from tradebot.errors import DataError
from tradebot.events import EventLog, MemorySink

from .data_helpers import dividends_on, make_prices, raw_history

GBX_INSTRUMENT = InstrumentConfig(
    symbol="ISF", yahoo_ticker="ISF.L", name="test", quote_unit=QuoteUnit.GBX, spread_bps=10.0
)


class FakeSource:
    """A DataSource that returns prepared data and records what it was asked for."""

    name = "fake"

    def __init__(self, histories: dict[str, RawHistory]) -> None:
        self.histories = histories
        self.calls: list[str] = []

    def fetch(self, ticker: str, start: dt.date, end: dt.date | None) -> RawHistory:
        self.calls.append(ticker)
        if ticker not in self.histories:
            raise DataError("unknown ticker " + ticker)
        return self.histories[ticker]


def pence_history() -> RawHistory:
    prices = make_prices(base=745.5)
    prices.iloc[15, prices.columns.get_loc("close")] *= 100  # one unit glitch
    prices.iloc[15, prices.columns.get_loc("high")] *= 100
    return raw_history(prices, "GBp", dividends_on(prices, [10], 7.2), ticker="ISF.L")


def update(store: BarStore, source: FakeSource) -> None:
    update_instrument(GBX_INSTRUMENT, source, store, dt.date(2024, 1, 1), None, "XLON", 0.15)


def test_update_converts_cleans_and_caches(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    source = FakeSource({"ISF.L": pence_history()})
    result = update_instrument(
        GBX_INSTRUMENT, source, store, dt.date(2024, 1, 1), None, "XLON", 0.15
    )
    assert result.prices["close"].max() < 10  # pounds, glitch fixed
    assert result.dividends.iloc[0] == pytest.approx(0.072)
    assert result.count(IssueAction.FIXED) >= 1

    loaded = store.load_clean("ISF")
    pd.testing.assert_frame_equal(loaded.prices, result.prices)
    pd.testing.assert_series_equal(loaded.dividends, result.dividends, check_freq=False)
    assert loaded.issues == result.issues

    meta = store.load_clean_meta("ISF")
    assert meta["rows"] == len(result.prices)
    assert meta["first_date"] == "2024-01-02"


def test_raw_copy_is_kept_unchanged(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    original = pence_history()
    update(store, FakeSource({"ISF.L": original}))
    raw, meta = store.load_raw("ISF")
    assert meta["currency"] == "GBp"
    assert meta["source"] == "fake"
    pd.testing.assert_frame_equal(raw.prices, original.prices, check_freq=False)


def test_reclean_works_offline(tmp_path: Path) -> None:
    store = BarStore(tmp_path)
    source = FakeSource({"ISF.L": pence_history()})
    first = update_instrument(
        GBX_INSTRUMENT, source, store, dt.date(2024, 1, 1), None, "XLON", 0.15
    )
    again = reclean_instrument(GBX_INSTRUMENT, store, "XLON", 0.15)
    assert source.calls == ["ISF.L"]  # no second download
    pd.testing.assert_frame_equal(again.prices, first.prices)


def test_wrong_quote_unit_in_config_fails_loudly(tmp_path: Path) -> None:
    wrong = InstrumentConfig(
        symbol="ISF", yahoo_ticker="ISF.L", name="t", quote_unit=QuoteUnit.GBP, spread_bps=10.0
    )
    with pytest.raises(DataError, match="fix quote_unit"):
        update_instrument(
            wrong,
            FakeSource({"ISF.L": pence_history()}),
            BarStore(tmp_path),
            dt.date(2024, 1, 1),
            None,
            "XLON",
            0.15,
        )


def test_missing_cache_has_a_helpful_error(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="run 'tradebot fetch'"):
        BarStore(tmp_path).load_clean("VUSA")


def test_to_bars_gives_exact_decimals() -> None:
    prices = make_prices(count=5, base=7.455)
    bars = to_bars("ISF", prices)
    assert len(bars) == 5
    assert bars[0].open == Decimal("7.455")
    assert bars[0].date == dt.date(2024, 1, 2)
    assert all(isinstance(bar.close, Decimal) for bar in bars)


def test_run_fetch_logs_issues_and_continues_after_errors(
    tmp_path: Path, raw_config: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    config = Config.model_validate(raw_config)
    vusa = make_prices(base=90.0)
    source = FakeSource({"VUSA.L": raw_history(vusa, "GBP", ticker="VUSA.L")})
    sink = MemorySink()
    log = EventLog("test", [sink])

    code = run_fetch(config, ["EQQQ", "VUSA"], BarStore(tmp_path), log, source)

    assert code == 1  # EQQQ failed...
    assert BarStore(tmp_path).load_clean("VUSA").prices.shape[0] == len(vusa)  # ...VUSA still done
    assert [event["kind"] for event in sink.events] == ["ERROR"]
    output = capsys.readouterr()
    assert "VUSA" in output.out
    assert "EQQQ" in output.err


class TestYahooNormalisation:
    def yahoo_frame(self) -> pd.DataFrame:
        index = pd.DatetimeIndex(
            ["2024-01-02", "2024-01-03", "2024-01-04"], tz="Europe/London", name="Date"
        )
        return pd.DataFrame(
            {
                "Open": [745.0, 746.0, 747.0],
                "High": [748.0, 749.0, 750.0],
                "Low": [744.0, 745.0, 746.0],
                "Close": [746.0, 747.0, 748.0],
                "Adj Close": [700.0, 701.0, 702.0],
                "Volume": [1000, 2000, 3000],
                "Dividends": [0.0, 7.2, 0.0],
                "Stock Splits": [0.0, 0.0, 0.0],
                "Capital Gains": [0.0, 0.0, 0.0],
            },
            index=index,
        )

    def test_columns_dates_and_events(self) -> None:
        raw = normalise_yahoo_frame("ISF.L", self.yahoo_frame(), {"currency": "GBp"})
        assert raw.currency == "GBp"
        assert list(raw.prices.columns) == ["open", "high", "low", "close", "volume"]
        assert raw.prices.index.tz is None
        assert raw.prices.index[0] == pd.Timestamp("2024-01-02")
        assert raw.prices["close"].iloc[0] == 746.0  # raw close, not "Adj Close"
        assert list(raw.dividends.index) == [pd.Timestamp("2024-01-03")]
        assert raw.splits.empty

    def test_empty_frame_is_an_error(self) -> None:
        with pytest.raises(DataError, match="no data"):
            normalise_yahoo_frame("NOPE.L", pd.DataFrame(), {"currency": "GBP"})

    def test_missing_currency_is_an_error(self) -> None:
        with pytest.raises(DataError, match="currency"):
            normalise_yahoo_frame("ISF.L", self.yahoo_frame(), {})
