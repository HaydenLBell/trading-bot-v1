"""Domain types must refuse impossible values, especially anything touching money."""

from __future__ import annotations

import dataclasses
import datetime as dt
from decimal import Decimal

import pytest

from tradebot.domain import (
    Bar,
    CashFlow,
    CashFlowKind,
    Fill,
    OrderIntent,
    OrderPurpose,
    PositionState,
    ReasonCode,
    RiskDecision,
    Side,
    Signal,
    Target,
    make_client_order_id,
)

DAY = dt.date(2024, 3, 1)
D = Decimal


def make_intent(**changes: object) -> OrderIntent:
    values: dict[str, object] = {
        "client_order_id": "mr-VUSA-2024-03-01-ENTRY",
        "strategy": "mr",
        "symbol": "VUSA",
        "side": Side.BUY,
        "quantity": D("3"),
        "purpose": OrderPurpose.ENTRY,
        "reference_price": D("90.50"),
        "date": DAY,
        "reason": "RSI dip",
    }
    values.update(changes)
    return OrderIntent(**values)  # type: ignore[arg-type]


class TestBar:
    def test_valid_bar(self) -> None:
        bar = Bar("VUSA", DAY, D("10"), D("11"), D("9"), D("10.5"), 1000)
        assert bar.close == D("10.5")

    def test_high_below_close_is_impossible(self) -> None:
        with pytest.raises(ValueError, match="impossible bar"):
            Bar("VUSA", DAY, D("10"), D("10.2"), D("9"), D("10.5"), 1000)

    def test_low_above_open_is_impossible(self) -> None:
        with pytest.raises(ValueError, match="impossible bar"):
            Bar("VUSA", DAY, D("10"), D("11"), D("10.1"), D("10.5"), 1000)

    @pytest.mark.parametrize("price", [D("0"), D("-1")])
    def test_non_positive_price_rejected(self, price: Decimal) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            Bar("VUSA", DAY, price, D("11"), D("9"), D("10"), 1000)

    def test_bars_are_frozen(self) -> None:
        bar = Bar("VUSA", DAY, D("10"), D("11"), D("9"), D("10.5"), 1000)
        with pytest.raises(dataclasses.FrozenInstanceError):
            bar.close = D("99")  # type: ignore[misc]


class TestPositionStateAndSignal:
    def test_flat_cannot_have_bars_held(self) -> None:
        with pytest.raises(ValueError, match="FLAT"):
            PositionState(Target.FLAT, 3)

    def test_negative_bars_held_rejected(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            PositionState(Target.LONG, -1)

    def test_flat_constructor(self) -> None:
        assert PositionState.flat() == PositionState(Target.FLAT, 0)

    def test_there_is_no_short_target(self) -> None:
        assert {t.value for t in Target} == {"FLAT", "LONG"}

    def test_signal_needs_a_reason(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            Signal("mr", "VUSA", DAY, Target.LONG, "")


class TestOrderIntent:
    def test_valid_entry(self) -> None:
        intent = make_intent()
        assert intent.notional == D("271.50")

    def test_entry_must_be_a_buy(self) -> None:
        with pytest.raises(ValueError, match="short selling"):
            make_intent(side=Side.SELL)

    @pytest.mark.parametrize("purpose", [OrderPurpose.EXIT, OrderPurpose.STOP])
    def test_exits_and_stops_must_be_sells(self, purpose: OrderPurpose) -> None:
        with pytest.raises(ValueError, match="must be SELLs"):
            make_intent(purpose=purpose, side=Side.BUY)

    @pytest.mark.parametrize("quantity", [D("0"), D("-2")])
    def test_quantity_must_be_positive(self, quantity: Decimal) -> None:
        with pytest.raises(ValueError, match="quantity"):
            make_intent(quantity=quantity)

    def test_only_entries_add_risk(self) -> None:
        assert not OrderPurpose.ENTRY.reduces_risk
        assert OrderPurpose.EXIT.reduces_risk
        assert OrderPurpose.STOP.reduces_risk


def test_client_order_id_is_deterministic() -> None:
    first = make_client_order_id("mr", "VUSA", DAY, OrderPurpose.ENTRY)
    second = make_client_order_id("mr", "VUSA", DAY, OrderPurpose.ENTRY)
    assert first == second == "mr-VUSA-2024-03-01-ENTRY"
    assert make_client_order_id("mr", "VUSA", DAY, OrderPurpose.EXIT) != first


def test_risk_decision_flag_must_match_reason() -> None:
    with pytest.raises(ValueError, match="approved must match"):
        RiskDecision("d1", make_intent(), True, ReasonCode.REJECT_HALTED, "")
    with pytest.raises(ValueError, match="approved must match"):
        RiskDecision("d1", make_intent(), False, ReasonCode.APPROVED, "")


class TestFill:
    def test_buy_cash_change_includes_commission(self) -> None:
        fill = Fill("id", "VUSA", Side.BUY, D("3"), D("90.55"), D("1.16"), DAY)
        assert fill.cash_change == D("-272.81")  # 271.65 + 1.16

    def test_sell_cash_change_net_of_commission(self) -> None:
        fill = Fill("id", "VUSA", Side.SELL, D("3"), D("92.00"), D("1.16"), DAY)
        assert fill.cash_change == D("274.84")  # 276.00 - 1.16

    def test_negative_commission_rejected(self) -> None:
        with pytest.raises(ValueError, match="commission"):
            Fill("id", "VUSA", Side.BUY, D("1"), D("90"), D("-0.01"), DAY)


class TestCashFlow:
    def test_contribution_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="CONTRIBUTION"):
            CashFlow(CashFlowKind.CONTRIBUTION, D("-100"), DAY)

    def test_fee_must_be_negative(self) -> None:
        with pytest.raises(ValueError, match="fee"):
            CashFlow(CashFlowKind.ACCOUNT_FEE, D("3"), DAY)

    def test_valid_dividend(self) -> None:
        flow = CashFlow(CashFlowKind.DIVIDEND, D("1.23"), DAY, symbol="VUSA")
        assert flow.amount == D("1.23")
