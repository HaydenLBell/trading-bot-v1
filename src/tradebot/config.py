"""Load and validate the TOML configuration.

Design rules:
- Every model forbids unknown keys, so a typo such as ``max_drawdwn_halt_pct``
  is an error rather than a silently ignored line.
- Risk limits have no defaults in code. If one is missing, loading fails.
- Floats are parsed as ``Decimal`` so money values are exact
  (``0.1`` stays ``0.1``, not ``0.1000000000000000055...``).
- Models are frozen: configuration cannot change while the bot runs.
"""

from __future__ import annotations

import datetime as dt
import tomllib
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tradebot.errors import ConfigError

# Reusable constrained types
Fraction = Annotated[Decimal, Field(gt=0, le=1)]  # 0 < x <= 1
NonNegativeMoney = Annotated[Decimal, Field(ge=0)]
PositiveMoney = Annotated[Decimal, Field(gt=0)]
PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeBps = Annotated[float, Field(ge=0, le=1000)]
RsiLevel = Annotated[float, Field(gt=0, lt=100)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QuoteUnit(StrEnum):
    """How an instrument's price is quoted. LSE uses both."""

    GBP = "GBP"  # pounds
    GBX = "GBp"  # pence


class CommissionPreset(StrEnum):
    IBKR_TIERED = "ibkr_tiered"
    IBKR_FIXED = "ibkr_fixed"
    ZERO = "zero"


class SizingMode(StrEnum):
    EQUAL_WEIGHT = "equal_weight"
    RISK_BASED = "risk_based"


class StopMode(StrEnum):
    ATR = "atr"
    FIXED_PCT = "fixed_pct"
    NONE = "none"


class RunConfig(_Model):
    base_currency: str = Field(pattern="^GBP$")


class DataConfig(_Model):
    source: str = Field(pattern="^yahoo$")
    cache_dir: Path
    calendar: str
    max_bar_age_trading_days: PositiveInt
    max_abs_daily_return: Fraction


class InstrumentConfig(_Model):
    symbol: str = Field(min_length=1, pattern="^[A-Z0-9]+$")
    yahoo_ticker: str = Field(min_length=1)
    name: str
    quote_unit: QuoteUnit
    spread_bps: NonNegativeBps


class CapitalConfig(_Model):
    starting_gbp: PositiveMoney
    monthly_contribution_gbp: NonNegativeMoney
    cash_interest_rate: Annotated[Decimal, Field(ge=0, lt=1)]


class IbkrTieredConfig(_Model):
    rate: Fraction
    min_gbp: NonNegativeMoney
    exchange_fee_rate: Annotated[Decimal, Field(ge=0, lt=1)]
    exchange_fee_min_gbp: NonNegativeMoney
    clearing_fee_gbp: NonNegativeMoney


class IbkrFixedConfig(_Model):
    rate: Fraction
    min_gbp: NonNegativeMoney


class CostsConfig(_Model):
    commission_preset: CommissionPreset
    slippage_bps: NonNegativeBps
    monthly_account_fee_gbp: NonNegativeMoney
    stress_multiplier: Annotated[Decimal, Field(ge=1, le=10)]
    ibkr_tiered: IbkrTieredConfig
    ibkr_fixed: IbkrFixedConfig


class SizingConfig(_Model):
    mode: SizingMode
    risk_per_trade_pct: Fraction
    allow_fractional: bool


class StopConfig(_Model):
    mode: StopMode
    atr_period: PositiveInt
    atr_multiple: Annotated[Decimal, Field(gt=0, le=20)]
    fixed_pct: Fraction


class RiskConfig(_Model):
    """Risk limits. Deliberately no defaults: every limit must be stated."""

    allowed_symbols: tuple[str, ...] = Field(min_length=1)
    max_gross_exposure: Fraction  # <= 1 means no leverage is even configurable
    max_position_pct: Fraction
    max_concurrent_positions: PositiveInt
    cash_buffer_pct: Annotated[Decimal, Field(ge=0, lt=1)]
    max_cost_pct_of_order: Fraction
    max_order_value_gbp: PositiveMoney
    price_band_pct: Fraction
    max_entries_per_day: PositiveInt
    daily_loss_halt_pct: Fraction
    max_drawdown_halt_pct: Fraction
    sizing: SizingConfig
    stop: StopConfig

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.max_position_pct > self.max_gross_exposure:
            raise ValueError("max_position_pct cannot exceed max_gross_exposure")
        if len(set(self.allowed_symbols)) != len(self.allowed_symbols):
            raise ValueError("allowed_symbols contains duplicates")
        if self.sizing.mode == SizingMode.RISK_BASED and self.stop.mode == StopMode.NONE:
            raise ValueError(
                "risk_based sizing needs a stop: set risk.stop.mode to atr or fixed_pct"
            )
        return self


class SplitsConfig(_Model):
    tune_end: dt.date
    validate_end: dt.date

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if not self.tune_end < self.validate_end:
            raise ValueError("tune_end must be before validate_end")
        return self


class BacktestConfig(_Model):
    start: dt.date
    end: dt.date | None = None  # None = latest available data
    splits: SplitsConfig

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if not self.start < self.splits.tune_end:
            raise ValueError("backtest.start must be before splits.tune_end")
        if self.end is not None and self.end <= self.start:
            raise ValueError("backtest.end must be after backtest.start")
        return self


class MeanReversionConfig(_Model):
    trend_sma_period: PositiveInt
    rsi_period: Annotated[int, Field(ge=2)]
    entry_rsi_below: RsiLevel
    exit_rsi_above: RsiLevel
    max_bars_held: PositiveInt

    @model_validator(mode="after")
    def _check_levels(self) -> Self:
        if not self.entry_rsi_below < self.exit_rsi_above:
            raise ValueError("entry_rsi_below must be lower than exit_rsi_above")
        return self


class MaCrossoverConfig(_Model):
    fast_period: PositiveInt
    slow_period: PositiveInt

    @model_validator(mode="after")
    def _check_periods(self) -> Self:
        if not self.fast_period < self.slow_period:
            raise ValueError("fast_period must be shorter than slow_period")
        return self


class StrategiesConfig(_Model):
    mean_reversion: MeanReversionConfig
    ma_crossover: MaCrossoverConfig


class Config(_Model):
    """The whole configuration file."""

    run: RunConfig
    data: DataConfig
    instruments: tuple[InstrumentConfig, ...] = Field(min_length=1)
    capital: CapitalConfig
    costs: CostsConfig
    risk: RiskConfig
    backtest: BacktestConfig
    strategies: StrategiesConfig

    @model_validator(mode="after")
    def _check_cross_references(self) -> Self:
        symbols = [instrument.symbol for instrument in self.instruments]
        if len(set(symbols)) != len(symbols):
            raise ValueError("instrument symbols must be unique")
        unknown = sorted(set(self.risk.allowed_symbols) - set(symbols))
        if unknown:
            message = "risk.allowed_symbols lists unknown instruments: " + ", ".join(unknown)
            raise ValueError(message)
        return self

    def instrument(self, symbol: str) -> InstrumentConfig:
        """Return the instrument with this symbol, or raise ``KeyError``."""
        for instrument in self.instruments:
            if instrument.symbol == symbol:
                return instrument
        raise KeyError(symbol)


def parse_toml(text: str) -> dict[str, Any]:
    """Parse TOML text into a dictionary, with floats as exact ``Decimal`` values."""
    try:
        return tomllib.loads(text, parse_float=Decimal)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError("config is not valid TOML: " + str(exc)) from exc


def config_from_dict(raw: dict[str, Any]) -> Config:
    """Validate an already-parsed configuration dictionary."""
    try:
        return Config.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError("config is invalid:\n" + str(exc)) from exc


def parse_config(text: str) -> Config:
    """Parse and validate configuration from TOML text."""
    return config_from_dict(parse_toml(text))


def load_config(path: Path) -> Config:
    """Read, parse and validate a configuration file."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError("cannot read config file " + str(path) + ": " + str(exc)) from exc
    return parse_config(text)
