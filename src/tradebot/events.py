"""Structured event log: one JSON object per line (JSON Lines).

Every signal, risk decision, order, fill, cash flow and halt change is recorded
here, so any run can be reconstructed afterwards. Money is written as a string
(``"123.45"``) so no precision is lost on the way to disk and back.

Each event has:
- ``seq``: position in this run's log, starting at 1
- ``run_id``: which run produced it
- ``kind``: an ``EventKind`` value
- ``as_of``: the market date the event belongs to (simulated time in a backtest)
- ``logged_at``: wall-clock UTC time it was written
- ``data``: the payload
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import sys
from collections.abc import Iterator
from decimal import Decimal
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger("tradebot")


class EventKind(StrEnum):
    RUN_START = "RUN_START"
    RUN_END = "RUN_END"
    SIGNAL = "SIGNAL"
    RISK_DECISION = "RISK_DECISION"
    ORDER_SUBMITTED = "ORDER_SUBMITTED"
    ORDER_REJECTED_BY_BROKER = "ORDER_REJECTED_BY_BROKER"
    FILL = "FILL"
    CASH_FLOW = "CASH_FLOW"
    HALT_CHANGE = "HALT_CHANGE"
    DATA_ISSUE = "DATA_ISSUE"
    ERROR = "ERROR"


def to_jsonable(value: Any) -> Any:
    """Convert domain objects into plain JSON types.

    Dataclass fields whose names start with ``_`` are skipped, so private values
    such as an approval key never reach the log.
    """
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        result = {}
        for item in dataclasses.fields(value):
            if item.name.startswith("_"):
                continue
            result[item.name] = to_jsonable(getattr(value, item.name))
        return result
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [to_jsonable(item) for item in value]
    raise TypeError("cannot log value of type " + type(value).__name__)


class EventSink(Protocol):
    """Somewhere events are written to."""

    def write(self, event: dict[str, Any]) -> None: ...

    def close(self) -> None: ...


class MemorySink:
    """Keeps events in a list. Used by tests and for in-process analysis."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def write(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    def close(self) -> None:
        pass


class JsonlFileSink:
    """Appends events to a JSON Lines file, flushing after every line.

    Flushing each line means a crash loses at most the event being written.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")

    def write(self, event: dict[str, Any]) -> None:
        self._file.write(json.dumps(event, separators=(",", ":")) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class EventLog:
    """Records events to one or more sinks and mirrors a short line to the console log."""

    def __init__(self, run_id: str, sinks: list[EventSink]) -> None:
        if not sinks:
            raise ValueError("EventLog needs at least one sink")
        self.run_id = run_id
        self._sinks = sinks
        self._seq = 0

    def record(self, kind: EventKind, as_of: dt.date, data: Any) -> dict[str, Any]:
        """Write one event and return it as it was written."""
        self._seq += 1
        event = {
            "seq": self._seq,
            "run_id": self.run_id,
            "kind": kind.value,
            "as_of": as_of.isoformat(),
            "logged_at": dt.datetime.now(dt.UTC).isoformat(),
            "data": to_jsonable(data),
        }
        for sink in self._sinks:
            sink.write(event)
        logger.debug("event %s %s", kind.value, as_of.isoformat())
        return event

    def close(self) -> None:
        for sink in self._sinks:
            sink.close()


def read_events(path: Path) -> Iterator[dict[str, Any]]:
    """Read events back from a JSON Lines file, in order."""
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def configure_console_logging(level: int = logging.INFO) -> None:
    """Send human-readable log lines to stderr."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("tradebot")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
