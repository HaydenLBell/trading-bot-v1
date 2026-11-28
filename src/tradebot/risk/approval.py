"""Single-use approval tickets: how "every order passes the risk manager" is enforced.

Python cannot make anything truly private, so this uses three layers:

1. ``ApprovedOrder`` cannot be constructed without a module-private key.
2. Every approval is recorded in a registry. ``consume()`` checks that the order
   presented is exactly the one that was approved, so copying an approval and
   changing its quantity (for example with ``dataclasses.replace``) fails.
3. ``consume()`` removes the approval, so the same ticket cannot be submitted twice.

Brokers must call ``consume()`` before doing anything with an order. Tests check
that strategies never import this package.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field

from tradebot.domain import OrderIntent
from tradebot.errors import UnapprovedOrderError

_APPROVAL_KEY = object()
_issued: dict[str, OrderIntent] = {}
_lock = threading.Lock()


@dataclass(frozen=True, slots=True)
class ApprovedOrder:
    """An order intent that has passed every risk check. Only ``issue_approval`` makes these."""

    intent: OrderIntent
    decision_id: str
    _key: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._key is not _APPROVAL_KEY:
            raise UnapprovedOrderError("ApprovedOrder can only be created by the risk manager")


def new_decision_id() -> str:
    """Return a unique ID for a risk decision."""
    return uuid.uuid4().hex


def issue_approval(intent: OrderIntent, decision_id: str) -> ApprovedOrder:
    """Create an approval ticket. Intended to be called only by ``RiskManager``."""
    with _lock:
        if decision_id in _issued:
            raise UnapprovedOrderError("decision_id already used: " + decision_id)
        _issued[decision_id] = intent
    return ApprovedOrder(intent, decision_id, _APPROVAL_KEY)


def consume(order: object) -> OrderIntent:
    """Validate and use up an approval. Returns the approved intent.

    Raises ``UnapprovedOrderError`` if the object is not an ``ApprovedOrder``, was
    never issued, has already been used, or has been altered since approval.
    """
    if not isinstance(order, ApprovedOrder):
        raise UnapprovedOrderError("broker received something that is not an ApprovedOrder")
    with _lock:
        approved_intent = _issued.get(order.decision_id)
        if approved_intent is None:
            raise UnapprovedOrderError("approval unknown or already used: " + order.decision_id)
        if approved_intent != order.intent:
            raise UnapprovedOrderError("order was altered after approval: " + order.decision_id)
        del _issued[order.decision_id]
    return approved_intent


def outstanding_approvals() -> int:
    """Number of approvals issued but not yet consumed (useful for tests and checks)."""
    with _lock:
        return len(_issued)
