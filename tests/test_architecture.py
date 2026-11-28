"""Structural rules from the spec, checked by reading the source code.

- Strategies must not import brokers, risk, portfolio or events: they output signals only.
- Only the risk package may issue approvals.
These pass trivially while packages are empty, and start protecting as code is added.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "tradebot"

FORBIDDEN_FOR_STRATEGIES = (
    "tradebot.execution",
    "tradebot.risk",
    "tradebot.portfolio",
    "tradebot.engine",
    "tradebot.events",
)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _names_used(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.alias):
            names.add(node.name)
    return names


def test_strategies_cannot_reach_orders_or_risk() -> None:
    offenders = []
    for path in sorted((SRC / "strategies").glob("*.py")):
        for module in _imported_modules(path):
            if module.startswith(FORBIDDEN_FOR_STRATEGIES):
                offenders.append(path.name + " imports " + module)
    assert offenders == []


def test_only_risk_package_issues_approvals() -> None:
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        if (SRC / "risk") in path.parents:
            continue
        used = _names_used(path)
        for name in ("issue_approval", "_APPROVAL_KEY"):
            if name in used:
                offenders.append(str(path.relative_to(SRC)) + " uses " + name)
    assert offenders == []
