"""Command-line entry point. More commands arrive with later pieces."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tradebot.config import load_config
from tradebot.errors import ConfigError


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradebot")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check-config", help="validate a config file")
    check.add_argument("path", type=Path, nargs="?", default=Path("config/default.toml"))

    args = parser.parse_args(argv)
    if args.command == "check-config":
        return _check_config(args.path)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
