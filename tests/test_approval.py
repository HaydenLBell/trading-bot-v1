"""The approval ticket is what makes the risk manager impossible to bypass by accident."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest

from tradebot.errors import UnapprovedOrderError
from tradebot.risk.approval import (
    ApprovedOrder,
    consume,
    issue_approval,
    new_decision_id,
    outstanding_approvals,
)

from .test_domain import make_intent


def test_cannot_construct_approval_directly() -> None:
    with pytest.raises(UnapprovedOrderError):
        ApprovedOrder(make_intent(), "fake", object())


def test_issue_then_consume_returns_the_intent() -> None:
    intent = make_intent()
    before = outstanding_approvals()
    approved = issue_approval(intent, new_decision_id())
    assert outstanding_approvals() == before + 1
    assert consume(approved) == intent
    assert outstanding_approvals() == before


def test_approval_is_single_use() -> None:
    approved = issue_approval(make_intent(), new_decision_id())
    consume(approved)
    with pytest.raises(UnapprovedOrderError, match="already used"):
        consume(approved)


def test_altering_an_approved_order_is_detected() -> None:
    approved = issue_approval(make_intent(quantity=Decimal("3")), new_decision_id())
    bigger = dataclasses.replace(approved, intent=make_intent(quantity=Decimal("300")))
    with pytest.raises(UnapprovedOrderError, match="altered"):
        consume(bigger)
    consume(approved)  # the genuine one still works


def test_non_approval_objects_are_rejected() -> None:
    with pytest.raises(UnapprovedOrderError, match="not an ApprovedOrder"):
        consume(make_intent())


def test_decision_ids_cannot_be_reused() -> None:
    decision_id = new_decision_id()
    approved = issue_approval(make_intent(), decision_id)
    with pytest.raises(UnapprovedOrderError, match="already used"):
        issue_approval(make_intent(), decision_id)
    consume(approved)
