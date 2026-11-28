# tradebot

Daily-bar trading system for UK-listed UCITS ETFs. One code path for backtest,
paper and live; every order passes a risk manager that strategies cannot reach.
Full specification: [docs/spec.md](docs/spec.md).

Status: **Phase 1, step 2** — config, domain types, approval tickets, event log, data layer.

## Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Commands

```bash
tradebot check-config                     # validates config/default.toml
tradebot fetch                            # download all instruments from Yahoo, clean, cache
tradebot fetch --symbol VUSA              # just one (repeatable)
tradebot fetch --offline                  # re-clean the cached raw downloads, no network
tradebot data-report                      # summary + every fix/drop/flag, from the cache
```

Data lands in `data_cache/<SYMBOL>/` (raw copy + cleaned copy + issues), and each
fetch writes an event log to `runs/`. Both folders are git-ignored.

## Checks

```bash
pytest                 # tests
ruff check src tests   # lint
mypy                   # strict type check
```

## Layout

| Path | Purpose |
|---|---|
| `config/default.toml` | All parameters and risk limits. Unknown or missing keys are errors. |
| `src/tradebot/config.py` | Loads and validates the config (pydantic, frozen, exact decimals). |
| `src/tradebot/domain.py` | Value types: Bar, Signal, PositionState, OrderIntent, Fill, CashFlow... |
| `src/tradebot/risk/approval.py` | Single-use approval tickets: the only way an order reaches a broker. |
| `src/tradebot/events.py` | JSON Lines event log of every signal, decision, order and fill. |
| `src/tradebot/data/` | Yahoo adapter, LSE calendar, validation/cleaning, Parquet cache, pipeline. |
| `tests/test_architecture.py` | Fails if a strategy imports risk/execution, or anything outside `risk` issues approvals. |

Secrets go in `.env` (git-ignored); see `.env.example`.
