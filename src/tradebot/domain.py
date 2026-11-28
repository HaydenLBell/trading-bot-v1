"""Core value types shared by every part of the system.

Money and quantities are ``Decimal`` so accounting is exact and tests can
compare money with ``==``. Indicator maths (in pandas) uses floats; values
cross into ``Decimal`` at the boundary.

All types are frozen dataclasses: once created they cannot be changed, which
makes them safe to log, pass around and compare.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class Target(StrEnum):
    """The position a strategy wants. There is no SHORT: short selling is out of scope."""

    FLAT = "FLAT"
    LONG = "LONG"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderPurpose(StrEnum):
    """Why an order exists. Risk-reducing purposes are never blocked by limits."""

    ENTRY = "ENTRY"
    EXIT = "EXIT"
    STOP = "STOP"

    @property
    def reduces_risk(self) -> bool:
        return self is not OrderPurpose.ENTRY


class ReasonCode(StrEnum):
    """Machine-readable reason attached to every risk decision."""

    APPROVED = "APPROVED"
    REJECT_HALTED = "REJECT_HALTED"
    REJECT_NOT_ALLOWED = "REJECT_NOT_ALLOWED"
    REJECT_WOULD_SHORT = "REJECT_WOULD_SHORT"
    REJECT_INSUFFICIENT_CASH = "REJECT_INSUFFICIENT_CASH"
    REJECT_MAX_EXPOSURE = "REJECT_MAX_EXPOSURE"
    REJECT_MAX_POSITION = "REJECT_MAX_POSITION"
    REJECT_MAX_POSITIONS = "REJECT_MAX_POSITIONS"
    REJECT_COSTS_TOO_HIGH = "REJECT_COSTS_TOO_HIGH"
    REJECT_ORDER_VALUE_CAP = "REJECT_ORDER_VALUE_CAP"
    REJECT_PRICE_BAND = "REJECT_PRICE_BAND"
    REJECT_STALE_DATA = "REJECT_STALE_DATA"
    REJECT_MAX_ENTRIES = "REJECT_MAX_ENTRIES"
    REJECT_DUPLICATE_ORDER = "REJECT_DUPLICATE_ORDER"
    REJECT_ZERO_QUANTITY = "REJECT_ZERO_QUANTITY"


def _require_positive(name: str, value: Decimal) -> None:
    if not value > 0:
        raise ValueError(name + " must be positive, got " + str(value))


@dataclass(frozen=True, slots=True)
class Bar:
    """One daily bar of raw (unadjusted) prices, in pounds."""

    symbol: str
    date: dt.date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close"):
            _require_positive(name, getattr(self, name))
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("impossible bar for " + self.symbol + " on " + str(self.date))
        if self.volume < 0:
            raise ValueError("volume cannot be negative")


@dataclass(frozen=True, slots=True)
class PositionState:
    """Everything a strategy is allowed to know about its own position.

    No quantity, no cash, no prices paid: only whether it is in, and for how long.
    """

    target: Target
    bars_held: int

    def __post_init__(self) -> None:
        if self.bars_held < 0:
            raise ValueError("bars_held cannot be negative")
        if self.target is Target.FLAT and self.bars_held != 0:
            raise ValueError("a FLAT position cannot have bars_held")

    @classmethod
    def flat(cls) -> PositionState:
        return cls(Target.FLAT, 0)


@dataclass(frozen=True, slots=True)
class Signal:
    """A strategy's output: the position it wants after this bar, and why."""

    strategy: str
    symbol: str
    date: dt.date
    target: Target
    reason: str

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("a signal must give a reason")


def make_client_order_id(strategy: str, symbol: str, date: dt.date, purpose: OrderPurpose) -> str:
    """Build a deterministic order ID.

    The same decision always produces the same ID, so if a submission is retried
    the broker (or our own duplicate check) can recognise it instead of placing a
    second order.
    """
    return strategy + "-" + symbol + "-" + date.isoformat() + "-" + purpose.value


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A proposed order, before the risk manager has looked at it."""

    client_order_id: str
    strategy: str
    symbol: str
    side: Side
    quantity: Decimal
    purpose: OrderPurpose
    reference_price: Decimal  # last close used for sizing and the price-band check
    date: dt.date
    reason: str

    def __post_init__(self) -> None:
        _require_positive("quantity", self.quantity)
        _require_positive("reference_price", self.reference_price)
        if self.purpose is OrderPurpose.ENTRY and self.side is not Side.BUY:
            raise ValueError("an ENTRY must be a BUY: short selling is not allowed")
        if self.purpose.reduces_risk and self.side is not Side.SELL:
            raise ValueError("EXIT and STOP orders must be SELLs")

    @property
    def notional(self) -> Decimal:
        """Approximate order value at the reference price."""
        return self.quantity * self.reference_price


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """The risk manager's verdict on one intent. Logged whether approved or not."""

    decision_id: str
    intent: OrderIntent
    approved: bool
    reason_code: ReasonCode
    detail: str

    def __post_init__(self) -> None:
        if self.approved != (self.reason_code is ReasonCode.APPROVED):
            raise ValueError("approved must match reason_code")


@dataclass(frozen=True, slots=True)
class Fill:
    """An executed order. ``price`` already includes spread and slippage."""

    client_order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    commission: Decimal
    date: dt.date

    def __post_init__(self) -> None:
        _require_positive("quantity", self.quantity)
        _require_positive("price", self.price)
        if self.commission < 0:
            raise ValueError("commission cannot be negative")

    @property
    def cash_change(self) -> Decimal:
        """Effect on cash: negative for a buy, positive for a sale, fees always reduce it."""
        gross = self.quantity * self.price
        if self.side is Side.BUY:
            return -gross - self.commission
        return gross - self.commission


class CashFlowKind(StrEnum):
    CONTRIBUTION = "CONTRIBUTION"
    DIVIDEND = "DIVIDEND"
    INTEREST = "INTEREST"
    ACCOUNT_FEE = "ACCOUNT_FEE"


@dataclass(frozen=True, slots=True)
class CashFlow:
    """Cash moving in or out without a trade. Contributions are excluded from returns."""

    kind: CashFlowKind
    amount: Decimal  # positive = in, negative = out
    date: dt.date
    symbol: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if self.kind is CashFlowKind.ACCOUNT_FEE and self.amount > 0:
            raise ValueError("an account fee must be negative")
        if self.kind is not CashFlowKind.ACCOUNT_FEE and self.amount < 0:
            raise ValueError(self.kind.value + " cannot be negative")
