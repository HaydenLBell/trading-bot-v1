"""Local Parquet cache: download once, re-use forever, never hit the network in tests.

Layout, one folder per symbol::

    data_cache/VUSA/
        raw_prices.parquet      exactly what the source returned (source units)
        raw_dividends.parquet
        raw_splits.parquet
        raw_meta.json           ticker, currency, source, fetched_at
        clean_prices.parquet    after validate.py, in pounds, with a 'flagged' column
        clean_dividends.parquet
        issues.json             every DataIssue from cleaning
        clean_meta.json         row count, date range, issue counts

Keeping the raw copy means cleaning can be re-run (``tradebot fetch --offline``)
after a validation change, and any fix can be audited against the original.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pandas as pd

from tradebot.data.source import RawHistory
from tradebot.data.validate import CleanResult, DataIssue, IssueAction, IssueKind
from tradebot.errors import DataError


class BarStore:
    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir

    def _folder(self, symbol: str) -> Path:
        return self.cache_dir / symbol

    # --- raw -----------------------------------------------------------------

    def save_raw(self, symbol: str, raw: RawHistory, source: str, fetched_at: dt.datetime) -> None:
        folder = self._folder(symbol)
        folder.mkdir(parents=True, exist_ok=True)
        raw.prices.to_parquet(folder / "raw_prices.parquet")
        _series_to_parquet(raw.dividends, folder / "raw_dividends.parquet")
        _series_to_parquet(raw.splits, folder / "raw_splits.parquet")
        meta = {
            "symbol": symbol,
            "ticker": raw.ticker,
            "currency": raw.currency,
            "source": source,
            "fetched_at": fetched_at.isoformat(),
        }
        _write_json(folder / "raw_meta.json", meta)

    def load_raw(self, symbol: str) -> tuple[RawHistory, dict[str, Any]]:
        folder = self._folder(symbol)
        meta = _read_json(folder / "raw_meta.json", symbol)
        raw = RawHistory(
            ticker=meta["ticker"],
            currency=meta["currency"],
            prices=pd.read_parquet(folder / "raw_prices.parquet"),
            dividends=_series_from_parquet(folder / "raw_dividends.parquet"),
            splits=_series_from_parquet(folder / "raw_splits.parquet"),
        )
        return raw, meta

    # --- clean ---------------------------------------------------------------

    def save_clean(self, result: CleanResult, cleaned_at: dt.datetime) -> None:
        folder = self._folder(result.symbol)
        folder.mkdir(parents=True, exist_ok=True)
        result.prices.to_parquet(folder / "clean_prices.parquet")
        _series_to_parquet(result.dividends, folder / "clean_dividends.parquet")
        issues = [_issue_to_dict(issue) for issue in result.issues]
        _write_json(folder / "issues.json", issues)
        meta: dict[str, Any] = {
            "symbol": result.symbol,
            "cleaned_at": cleaned_at.isoformat(),
            "rows": len(result.prices),
            "first_date": None,
            "last_date": None,
            "flagged_rows": int(result.prices["flagged"].sum()),
            "issues": {action.value: result.count(action) for action in IssueAction},
        }
        if len(result.prices) > 0:
            meta["first_date"] = result.prices.index[0].date().isoformat()
            meta["last_date"] = result.prices.index[-1].date().isoformat()
        _write_json(folder / "clean_meta.json", meta)

    def load_clean(self, symbol: str) -> CleanResult:
        folder = self._folder(symbol)
        path = folder / "clean_prices.parquet"
        if not path.exists():
            raise DataError("no cached data for " + symbol + ": run 'tradebot fetch' first")
        issues_raw = _read_json(folder / "issues.json", symbol)
        return CleanResult(
            symbol=symbol,
            prices=pd.read_parquet(path),
            dividends=_series_from_parquet(folder / "clean_dividends.parquet"),
            issues=[_issue_from_dict(item) for item in issues_raw],
        )

    def load_clean_meta(self, symbol: str) -> dict[str, Any]:
        result: dict[str, Any] = _read_json(self._folder(symbol) / "clean_meta.json", symbol)
        return result

    def has_raw(self, symbol: str) -> bool:
        return (self._folder(symbol) / "raw_meta.json").exists()


def _series_to_parquet(series: pd.Series, path: Path) -> None:
    frame = series.rename("amount").to_frame()
    frame.index.name = "date"
    frame.to_parquet(path)


def _series_from_parquet(path: Path) -> pd.Series:
    series: pd.Series = pd.read_parquet(path)["amount"]
    return series


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _read_json(path: Path, symbol: str) -> Any:
    if not path.exists():
        raise DataError("no cached data for " + symbol + ": run 'tradebot fetch' first")
    return json.loads(path.read_text(encoding="utf-8"))


def _issue_to_dict(issue: DataIssue) -> dict[str, str]:
    return {
        "symbol": issue.symbol,
        "date": issue.date.isoformat(),
        "kind": issue.kind.value,
        "action": issue.action.value,
        "detail": issue.detail,
    }


def _issue_from_dict(item: dict[str, str]) -> DataIssue:
    return DataIssue(
        symbol=item["symbol"],
        date=dt.date.fromisoformat(item["date"]),
        kind=IssueKind(item["kind"]),
        action=IssueAction(item["action"]),
        detail=item["detail"],
    )
