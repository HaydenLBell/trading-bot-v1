"""Config loading must fail loudly on anything missing, misspelt or unsafe."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pydantic
import pytest

from tradebot.cli import main
from tradebot.config import (
    CommissionPreset,
    QuoteUnit,
    config_from_dict,
    load_config,
    parse_config,
)
from tradebot.errors import ConfigError

from .conftest import DEFAULT_CONFIG_PATH


def test_default_config_loads() -> None:
    config = load_config(DEFAULT_CONFIG_PATH)
    assert config.costs.commission_preset is CommissionPreset.IBKR_TIERED
    assert config.instrument("ISF").quote_unit is QuoteUnit.GBX
    assert set(config.risk.allowed_symbols) <= {i.symbol for i in config.instruments}


def test_money_values_are_exact_decimals(default_config_text: str) -> None:
    config = parse_config(default_config_text)
    assert config.risk.cash_buffer_pct == Decimal("0.01")
    assert config.capital.starting_gbp == Decimal("500.00")
    # The classic float trap: 0.1 + 0.2 != 0.3. Decimals from TOML must not have it.
    assert isinstance(config.costs.ibkr_tiered.clearing_fee_gbp, Decimal)


def test_config_is_frozen(default_config_text: str) -> None:
    config = parse_config(default_config_text)
    with pytest.raises(pydantic.ValidationError):
        config.risk.max_gross_exposure = Decimal("2")  # type: ignore[misc]


def test_misspelt_key_is_rejected(raw_config: dict[str, Any]) -> None:
    raw_config["risk"]["max_drawdwn_halt_pct"] = raw_config["risk"].pop("max_drawdown_halt_pct")
    with pytest.raises(ConfigError, match="max_drawdwn_halt_pct"):
        config_from_dict(raw_config)


@pytest.mark.parametrize(
    "limit",
    [
        "max_gross_exposure",
        "max_position_pct",
        "cash_buffer_pct",
        "max_order_value_gbp",
        "daily_loss_halt_pct",
        "max_drawdown_halt_pct",
        "max_entries_per_day",
    ],
)
def test_missing_risk_limit_is_rejected(raw_config: dict[str, Any], limit: str) -> None:
    del raw_config["risk"][limit]
    with pytest.raises(ConfigError, match=limit):
        config_from_dict(raw_config)


def test_leverage_cannot_be_configured(raw_config: dict[str, Any]) -> None:
    raw_config["risk"]["max_gross_exposure"] = Decimal("1.5")
    with pytest.raises(ConfigError, match="max_gross_exposure"):
        config_from_dict(raw_config)


def test_position_larger_than_exposure_is_rejected(raw_config: dict[str, Any]) -> None:
    raw_config["risk"]["max_gross_exposure"] = Decimal("0.5")
    raw_config["risk"]["max_position_pct"] = Decimal("0.8")
    with pytest.raises(ConfigError, match="max_position_pct cannot exceed"):
        config_from_dict(raw_config)


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("risk", "max_order_value_gbp", Decimal("-1")),
        ("risk", "daily_loss_halt_pct", Decimal("0")),
        ("risk", "max_entries_per_day", 0),
        ("capital", "starting_gbp", Decimal("0")),
        ("capital", "monthly_contribution_gbp", Decimal("-100")),
        ("costs", "slippage_bps", Decimal("-5")),
    ],
)
def test_out_of_range_values_are_rejected(
    raw_config: dict[str, Any], section: str, key: str, value: object
) -> None:
    raw_config[section][key] = value
    with pytest.raises(ConfigError, match=key):
        config_from_dict(raw_config)


def test_allowed_symbol_must_be_a_configured_instrument(raw_config: dict[str, Any]) -> None:
    raw_config["risk"]["allowed_symbols"] = ["VUSA", "TSLA"]
    with pytest.raises(ConfigError, match="unknown instruments: TSLA"):
        config_from_dict(raw_config)


def test_duplicate_instruments_are_rejected(raw_config: dict[str, Any]) -> None:
    raw_config["instruments"].append(dict(raw_config["instruments"][0]))
    with pytest.raises(ConfigError, match="unique"):
        config_from_dict(raw_config)


def test_invalid_quote_unit_is_rejected(raw_config: dict[str, Any]) -> None:
    raw_config["instruments"][0]["quote_unit"] = "pence"
    with pytest.raises(ConfigError, match="quote_unit"):
        config_from_dict(raw_config)


def test_risk_based_sizing_requires_a_stop(raw_config: dict[str, Any]) -> None:
    raw_config["risk"]["sizing"]["mode"] = "risk_based"
    raw_config["risk"]["stop"]["mode"] = "none"
    with pytest.raises(ConfigError, match="needs a stop"):
        config_from_dict(raw_config)


def test_rsi_entry_must_be_below_exit(raw_config: dict[str, Any]) -> None:
    raw_config["strategies"]["mean_reversion"]["entry_rsi_below"] = Decimal("60")
    with pytest.raises(ConfigError, match="entry_rsi_below must be lower"):
        config_from_dict(raw_config)


def test_ma_fast_must_be_shorter_than_slow(raw_config: dict[str, Any]) -> None:
    raw_config["strategies"]["ma_crossover"]["fast_period"] = 100
    with pytest.raises(ConfigError, match="fast_period must be shorter"):
        config_from_dict(raw_config)


def test_splits_must_be_in_order(raw_config: dict[str, Any]) -> None:
    raw_config["backtest"]["splits"]["validate_end"] = raw_config["backtest"]["splits"]["tune_end"]
    with pytest.raises(ConfigError, match="tune_end must be before"):
        config_from_dict(raw_config)


def test_invalid_toml_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="not valid TOML"):
        parse_config("[risk\nmax = ")


def test_missing_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.toml")


def test_cli_check_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config", str(DEFAULT_CONFIG_PATH)]) == 0
    assert "Config OK" in capsys.readouterr().out
    bad = tmp_path / "bad.toml"
    bad.write_text("[run]\nbase_currency = 'USD'\n", encoding="utf-8")
    assert main(["check-config", str(bad)]) == 1
