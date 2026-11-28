"""The event log must keep exact values, never leak private fields, and survive a round trip."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from tradebot.domain import Fill, Side
from tradebot.events import (
    EventKind,
    EventLog,
    JsonlFileSink,
    MemorySink,
    read_events,
    to_jsonable,
)
from tradebot.risk.approval import consume, issue_approval, new_decision_id

from .test_domain import DAY, make_intent


def test_events_are_numbered_and_tagged() -> None:
    sink = MemorySink()
    log = EventLog("run-1", [sink])
    log.record(EventKind.RUN_START, DAY, {"mode": "backtest"})
    log.record(EventKind.SIGNAL, DAY, {"target": "LONG"})
    assert [e["seq"] for e in sink.events] == [1, 2]
    assert {e["run_id"] for e in sink.events} == {"run-1"}
    assert sink.events[1]["kind"] == "SIGNAL"
    assert sink.events[1]["as_of"] == "2024-03-01"


def test_decimals_are_logged_exactly() -> None:
    fill = Fill("id", "VUSA", Side.BUY, Decimal("3"), Decimal("90.5525"), Decimal("1.16"), DAY)
    data = to_jsonable(fill)
    assert data["price"] == "90.5525"
    assert data["side"] == "BUY"
    assert Decimal(data["price"]) == fill.price


def test_private_fields_are_never_logged() -> None:
    approved = issue_approval(make_intent(), new_decision_id())
    data = to_jsonable(approved)
    assert "_key" not in data
    assert data["intent"]["symbol"] == "VUSA"
    consume(approved)


def test_unloggable_types_raise() -> None:
    with pytest.raises(TypeError, match="cannot log"):
        to_jsonable(object())


def test_file_round_trip_and_append(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "events.jsonl"
    log = EventLog("run-1", [JsonlFileSink(path)])
    written = log.record(EventKind.FILL, DAY, {"price": Decimal("1.10")})
    log.close()

    second = EventLog("run-2", [JsonlFileSink(path)])
    second.record(EventKind.RUN_END, dt.date(2024, 3, 2), {})
    second.close()

    events = list(read_events(path))
    assert events[0] == written
    assert events[0]["data"]["price"] == "1.10"
    assert [e["run_id"] for e in events] == ["run-1", "run-2"]


def test_event_log_needs_a_sink() -> None:
    with pytest.raises(ValueError, match="sink"):
        EventLog("run", [])
