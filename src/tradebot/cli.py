"""Command-line entry point.

Commands:
    tradebot check-config [path]
    tradebot fetch [--config path] [--symbol S ...] [--offline]
    tradebot data-report [--config path] [--symbol S ...]
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from pathlib import Path

from tradebot.config import Config, load_config
from tradebot.data.pipeline import reclean_instrument, update_instrument
from tradebot.data.source import DataSource
from tradebot.data.store import BarStore
from tradebot.data.validate import CleanResult, IssueAction
from tradebot.errors import ConfigError, DataError
from tradebot.events import EventKind, EventLog, JsonlFileSink

DEFAULT_CONFIG = Path("config/default.toml")
RUNS_DIR = Path("runs")


def _check_config(path: Path) -> int:
    try:
        config = load_config(path)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    symbols = [instrument.symbol for instrument in config.instruments]
    print("Config OK:", path)
    print("  instruments:", ", ".join(symbols))
    print("  commission preset:", config.costs.commission_preset.value)
    print("  starting capital (GBP):", config.capital.starting_gbp)
    return 0


def _selected(config: Config, symbols: Sequence[str] | None) -> list[str]:
    known = [instrument.symbol for instrument in config.instruments]
    if not symbols:
        return known
    unknown = [symbol for symbol in symbols if symbol not in known]
    if unknown:
        raise ConfigError("not in config: " + ", ".join(unknown))
    return list(symbols)


def print_summary(result: CleanResult) -> None:
    """Print a short human-readable summary of one instrument's cleaned data."""
    prices = result.prices
    print(result.symbol)
    if prices.empty:
        print("  no rows")
        return
    print("  rows:", len(prices), " from", prices.index[0].date(), "to", prices.index[-1].date())
    print("  last close (GBP):", prices["close"].iloc[-1])
    print("  dividends:", len(result.dividends))
    print(
        "  issues: fixed",
        result.count(IssueAction.FIXED),
        "| dropped",
        result.count(IssueAction.DROPPED),
        "| flagged",
        result.count(IssueAction.FLAGGED),
        "| warnings",
        result.count(IssueAction.WARNING),
    )
    counts = result.counts_by_kind()
    for (action, kind), number in sorted(counts.items()):
        print("    ", action.value, kind.value, number)


def run_fetch(
    config: Config,
    symbols: Sequence[str],
    store: BarStore,
    log: EventLog,
    source: DataSource | None,
) -> int:
    """Fetch (or, with ``source=None``, re-clean from cache) each symbol. Returns an exit code."""
    exit_code = 0
    today = dt.date.today()
    for symbol in symbols:
        instrument = config.instrument(symbol)
        max_move = float(config.data.max_abs_daily_return)
        try:
            if source is None:
                result = reclean_instrument(instrument, store, config.data.calendar, max_move)
            else:
                result = update_instrument(
                    instrument,
                    source,
                    store,
                    config.backtest.start,
                    config.backtest.end,
                    config.data.calendar,
                    max_move,
                )
        except DataError as exc:
            print("ERROR", symbol + ":", exc, file=sys.stderr)
            log.record(EventKind.ERROR, today, {"symbol": symbol, "error": str(exc)})
            exit_code = 1
            continue
        for issue in result.issues:
            log.record(EventKind.DATA_ISSUE, issue.date, issue)
        print_summary(result)
    return exit_code


def _fetch(config_path: Path, symbols: Sequence[str] | None, offline: bool) -> int:
    from tradebot.data.yahoo import YahooSource

    try:
        config = load_config(config_path)
        chosen = _selected(config, symbols)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    run_id = "fetch-" + stamp
    log = EventLog(run_id, [JsonlFileSink(RUNS_DIR / (run_id + ".jsonl"))])
    try:
        source = None if offline else YahooSource()
        return run_fetch(config, chosen, BarStore(config.data.cache_dir), log, source)
    finally:
        log.close()


def _data_report(config_path: Path, symbols: Sequence[str] | None) -> int:
    try:
        config = load_config(config_path)
        chosen = _selected(config, symbols)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    store = BarStore(config.data.cache_dir)
    exit_code = 0
    for symbol in chosen:
        try:
            result = store.load_clean(symbol)
        except DataError as exc:
            print("ERROR", symbol + ":", exc, file=sys.stderr)
            exit_code = 1
            continue
        print_summary(result)
        for issue in result.issues:
            if issue.action is not IssueAction.WARNING:
                print("    ", issue.date, issue.action.value, issue.kind.value, "-", issue.detail)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradebot")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check-config", help="validate a config file")
    check.add_argument("path", type=Path, nargs="?", default=DEFAULT_CONFIG)

    fetch = commands.add_parser("fetch", help="download, clean and cache daily data")
    fetch.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    fetch.add_argument("--symbol", action="append", help="only this symbol (repeatable)")
    fetch.add_argument(
        "--offline", action="store_true", help="re-clean the cached raw data; no download"
    )

    report = commands.add_parser("data-report", help="summarise cached data and its issues")
    report.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    report.add_argument("--symbol", action="append", help="only this symbol (repeatable)")

    args = parser.parse_args(argv)
    if args.command == "check-config":
        return _check_config(args.path)
    if args.command == "fetch":
        return _fetch(args.config, args.symbol, args.offline)
    if args.command == "data-report":
        return _data_report(args.config, args.symbol)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
