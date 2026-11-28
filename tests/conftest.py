"""Shared test fixtures."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from tradebot.config import parse_toml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.toml"


@pytest.fixture(scope="session")
def default_config_text() -> str:
    return DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")


@pytest.fixture
def raw_config(default_config_text: str) -> dict[str, Any]:
    """A fresh, mutable copy of the default config as a dictionary."""
    return copy.deepcopy(parse_toml(default_config_text))
