# Trading Bot Specification — v0.2

Status: draft. Sections 5 and 8 are the original text, edited where noted.
All other sections are new. Every default value is a starting point to be
tested, not a fact. Lines marked **Why:** give the reasoning so it can be
challenged.

---

## 1. Purpose and success criteria

Build an automated trading system for UK-listed UCITS ETFs that is
**reliable and well tested first, profitable second**.

The system is a success when:
1. Backtest, paper and live modes run the same code path. Only the data
   feed, broker adapter and clock differ.
2. Every order passes through the risk manager, and this is enforced by
   tests, not by convention.
3. Every strategy is judged against buy-and-hold of the same ETF, after
   costs, out of sample, using the gate in section 10.
4. Every signal, risk decision, order and fill can be reconstructed from
   the logs.

A strategy making money is *not* a success criterion for version 1. A
correct system that shows a strategy has no edge has done its job.

## 2. Environment and constraints

- **Location and tax:** UK resident. Trading UK-listed UCITS ETFs in GBP.
- **Broker:** Interactive Brokers is the reference broker. The broker
  adapter interface must not assume IBKR, so that Trading 212 (whose
  public API supports Invest and Stocks ISA accounts) can be added. The
  choice is made before Phase 3 (see section 13).
- **Language:** Python 3.12+, type hints throughout, docstrings on public
  APIs, ruff + mypy clean.
- **Cost:** no paid services during development. That means free data,
  Telegram for alerts, and running on my own machine.
- **Capital (initial assumption):** small, around £100–£500 to start, with
  about £100 a month added. **Why it matters:** at this size, fixed
  per-order minimum fees dominate. The backtest must report results at the
  real account size, and a minimum viable account size (section 10).

## 3. Architecture

### Modes
| Mode | Data feed | Broker | Clock |
|---|---|---|---|
| Backtest | Historical replay from local cache | `SimBroker` | Simulated |
| Paper | Live/delayed daily bars | Broker paper account via adapter | Real |
| Live | Live/delayed daily bars | Broker live account via adapter | Real |

### Core loop (identical in every mode)
```
bar closes
  → data validated
  → strategy.on_bar(history_up_to_now, position_state) → Signal(target)
  → sizing: target → OrderIntent (quantity)
  → risk_manager.evaluate(intent) → ApprovedOrder | Rejection
  → risk_manager.protective_orders()   (stops; always evaluated)
  → broker.submit(ApprovedOrder)
  → fills → portfolio/ledger update
  → every step logged as a structured event
```

### Component rules
- **Strategy:** receives a read-only price history ending at the current
  bar and a read-only `PositionState` (LONG/FLAT, bars held). It returns a
  `Signal` with a target position (LONG or FLAT) and a reason. It has no
  access to cash, quantities, orders, the broker or the risk manager.
  **Why:** target positions are idempotent, so repeating a signal or
  restarting the bot never doubles a position. `PositionState` is needed
  for time stops, and it is not money information.
- **Sizing:** converts a target into a quantity of shares. It lives in the
  risk package.
- **Risk manager:** the only component that can create an `ApprovedOrder`.
  It owns stop-losses. See section 6.
- **Broker:** accepts only `ApprovedOrder`. It rejects anything else at
  runtime as a second line of defence.
- **Portfolio/ledger:** the single source of truth for cash and positions,
  reconciled against the broker in paper and live modes.

## 4. Scope

### Goals (version 1)
- Daily-bar strategies on a small universe of broad equity ETFs
- Backtesting with realistic costs, dividends and cash contributions
- Paper trading, then small live trading, through the same engine
- Telegram alerts and a remote halt

### Non-goals (version 1)
- Leverage, margin, CFDs or spread betting. Leverage may be reconsidered
  only after a strategy has shown a positive edge with acceptable drawdown
  in both paper and small live trading.
- Short selling
- Crypto
- Paid services (data, alerts, hosting) during development
- Intraday (hourly) bars. Deferred to Phase 6. **Why:** free hourly
  history is limited to about two years, which is too little to tune and
  validate a strategy.
- Mixing bot trading with long-term savings in the same account (see
  section 13)

## 5. Strategy

*(Edited: switched to daily bars, signals are now target positions, time
stop rescaled, overnight row removed.)*

### Approach
Strategies are pluggable. Each strategy receives price data and its own
position state, and outputs a target position (LONG or FLAT) per
instrument. "Sell" means "go flat", since there is no shorting. Strategies
know nothing about account size, cash, orders or risk.

### Benchmark
Every strategy is compared against buy-and-hold of the same ETF over the
same period, after costs, including dividends and the same cash
contributions. The benchmark runs through the same engine and cost model
as a strategy (`BuyAndHold`). A strategy that fails the gate in section 10
does not go live.

### Primary strategy: mean reversion with trend filter
Buy short-term dips in broad equity ETFs, only while the longer trend is
up. Bars are **daily**.

| Rule | Default (to be tested) | Neighbours to test |
|---|---|---|
| Trend filter | Close above 200-day SMA | 150, 250 |
| Entry | RSI(5) below 25 while trend filter is true | 20, 30 |
| Exit 1 (target) | RSI(5) above 55 | 50, 60 |
| Exit 2 (time stop) | Position held 10 bars (2 trading weeks) | 5, 15 |
| Exit 3 (stop-loss) | Set by risk manager (section 6) | with / without |

**Why the changes:** "24 bars ≈ 3 days" only makes sense with hourly bars.
On daily bars, a 200-bar SMA is the classic long-term trend filter this
strategy family was designed around. The time stop was rescaled to a
similar "give it a couple of weeks" horizon. Overnight holding is inherent
in daily bars; the with/without-overnight comparison moves to Phase 6
(hourly).

**Known risk:** stop-losses often *hurt* dip-buying strategies, because
they sell after a further dip just before the bounce. The stop is a
catastrophe stop (a safety net), set wide. The backtest reports its cost.

Parameter rules:
- Keep parameter count small; avoid tuning to the last decimal
- Tune on one period, validate on a separate later period, and keep a
  final untouched holdout (section 10)
- Results should hold up across neighbouring parameter values (the table
  above)
- Every parameter combination tried is logged, not just the best one

### Baseline strategy: moving-average crossover
- Daily bars. Go long when the 20-day MA crosses above the 100-day MA; go
  flat on the cross back below.
- Purpose: verify the full system end to end; not expected to go live

### Future candidates
- Momentum rotation across an ETF basket (daily or weekly rebalancing)
- Breakout (Donchian channel) on daily bars

## 6. Risk management

### Principles
1. **Single gate.** Every order, including stops, passes through
   `RiskManager`. Only `RiskManager` can create an `ApprovedOrder`.
2. **Deny by default / fail closed.** Missing, stale or invalid inputs
   (prices, equity, positions, config) cause entries to be rejected.
3. **Risk-reducing orders are never blocked** by trade-count, loss or
   drawdown limits. They are only checked for sanity: never sell more than
   the bot holds, and one working order per instrument.
   **Why:** a risk limit that stops you exiting a losing position adds risk.
4. **Config-driven.** All limits live in the config file and are validated
   at startup. A missing limit is a startup error, not a default.
5. **Limits cannot change at runtime.** Changing a limit requires a
   restart, and the change is logged.
6. **Every decision is logged** with a reason code (for example
   `REJECT_MAX_EXPOSURE`), including approvals.

### Pre-trade checks for entries (evaluated in this order)
| # | Check | Default | Why |
|---|---|---|---|
| 1 | Halt state is RUNNING | — | Kill switch |
| 2 | Instrument is on the allow-list | config list | No surprise tickers |
| 3 | Long only: resulting position ≥ 0 | — | No shorting |
| 4 | No leverage: order cost incl. fees ≤ available cash − buffer | buffer 1% | Cash can never go negative |
| 5 | Gross exposure after order ≤ limit | 1.0 × equity | No leverage |
| 6 | Position value ≤ max % of equity | 100% ÷ max positions | Concentration |
| 7 | Concurrent positions ≤ max | 1 | A small account can fund only one position |
| 8 | Estimated fees + half spread ≤ % of order value | 0.5% | Stops orders that costs make pointless |
| 9 | Order value ≤ absolute cap | £1,000 | Guards against a bad equity reading; raise deliberately |
| 10 | Reference price within band of last close | ±5% | Fat-finger / bad-data guard |
| 11 | Latest bar is fresh and passed validation | ≤ 1 trading day old | Stale-data guard |
| 12 | Entries today < max | 2 | Runaway-loop guard |
| 13 | No other working order for this instrument | — | Duplicates |

### Position sizing
- Default mode `equal_weight`: when a strategy goes LONG, buy
  `floor(allocatable cash ÷ price)` shares, where allocatable = equity ×
  max position % − buffer. **Why:** this matches the 100%-invested
  benchmark, so the comparison is fair.
- Optional mode `risk_based`: size so that (entry − stop) × quantity ≤
  `risk_per_trade_pct` × equity, capped by the checks above.
- Whole shares by default (`allow_fractional = false`). Sizing must handle
  "can't afford one share" by returning zero, not an error.

### Stops
- Default catastrophe stop: entry price − 3 × ATR(14), recalculated only
  at entry. Alternative: fixed % (default 8%). ATR (average true range) is
  the average daily price range, so the stop adapts to volatility.
- In backtests, a stop triggers if the day's low ≤ stop. The fill is at
  the stop price, or at the open if the price gapped below it, plus
  slippage.
- In live/paper: use a broker-resident stop order where the broker
  supports it. Otherwise the bot checks stops at each run, and the
  backtest must model the same check timing. **Why:** "what I test is what
  I run".

### Loss limits and halt states
| State | Trigger | Effect | Reset |
|---|---|---|---|
| RUNNING | — | Normal | — |
| HALT_ENTRIES | Daily loss ≥ 3% of start-of-day equity | No new entries; exits and stops still work | Automatic next trading day |
| HALT_ENTRIES (latched) | Drawdown ≥ 15% from equity peak | As above | Manual, locally via CLI only |
| HALT_ALL | `/stop`, reconciliation mismatch, repeated errors | No new orders of any kind; cancel working entry orders; broker-resident stops stay in place | Manual, locally via CLI only |

The halt state is persisted to disk so it survives restarts.

### Reconciliation (paper/live)
At every run start, compare the ledger's positions and cash with the
broker's. Any mismatch beyond rounding → HALT_ALL and an alert. The bot
only trades positions it opened itself (its ledger), never other holdings
in the account. Its equity is its own ledger, seeded from
`capital.starting_gbp`, not the account's total value. Entries also
require that the broker's actual free cash covers the order.

### Testing requirements
- A unit test for every check and every halt transition
- Property tests (hypothesis): cash ≥ 0, position ≥ 0, exposure ≤ 1, and
  quantity is an integer when fractional shares are disabled, for any
  generated sequence of prices and signals
- A test that `Broker.submit` rejects anything that is not an
  `ApprovedOrder`, and an import test that no strategy module imports
  `execution` or `risk`

## 7. Execution and costs

### Timing (daily bars)
- **Signal:** computed after the close of day t, using data up to and
  including day t.
- **Order:** submitted for the open of day t+1 (an opening-auction order
  where supported; otherwise a market order shortly after the open).
- **Backtest fill:** day t+1 open price, adjusted by half the spread plus
  slippage against you.
  **Why:** filling at day t's close would use a price that was not known
  when the decision was made (look-ahead bias).

### Cost model (all values in config, per instrument where relevant)
- **Commission:** pluggable presets.
  - `ibkr_tiered`: 0.05% with a £1 minimum, plus exchange and clearing fees
  - `ibkr_fixed`: 0.05% with a £3 minimum, all-inclusive
  - `zero`: Trading 212
- **Spread:** an assumed bid/ask spread in basis points per instrument,
  because free data has no historical bid/ask. Default 10 bps for liquid
  ETFs, wider at the open.
- **Slippage:** default 5 bps per side.
- **Account fees:** for example a monthly minimum activity fee, if the
  chosen account has one.
- **Stamp duty:** none. ETFs are exempt from UK stamp duty.
- **Cost stress test:** every evaluation is re-run with all costs ×2.

### Orders
- Each order carries a deterministic client order ID (strategy,
  instrument, date, purpose), so a retry can never create a duplicate.
  This matters because some broker APIs are not idempotent.
- One working order per instrument at a time.

## 8. Alerts

*(Original text, with additions marked.)*

- **Channel:** Telegram bot (free; created via Telegram's BotFather)
- **Alert on:**
  - trade placed / filled
  - order rejected
  - risk limit hit (daily loss, drawdown, max trades)
  - errors, lost broker connection, missed data
  - daily summary after market close
  - *(added)* halt state changes; reconciliation mismatch
- **Commands:** `/status` (positions, P&L), `/stop` (halt all trading:
  HALT_ALL in section 6)
- The alerts module is channel-agnostic so SMS or email can be added later
- *(added)* Commands are accepted only from a configured chat ID; all
  others are ignored and logged.
- *(added)* There is no remote "resume": resuming requires the local CLI.
  **Why:** a stolen phone or token can stop the bot but cannot start it.
- *(added)* The bot token comes from an environment variable.
- *(added)* Heartbeat: a "still alive" ping each trading day. Its absence
  is detected by a free external check service (for example the free tier
  of healthchecks.io), because a dead bot cannot alert anyone that it has
  died.
- *(added)* Alerts are rate-limited and deduplicated, so that a failure
  loop can't flood the chat.

## 9. Data

- **Source (Phase 1):** Yahoo Finance daily bars via `yfinance`. It is free
  but unofficial and occasionally breaks. Mitigations: download once into a
  local Parquet cache, never fetch from the network in tests, and keep the
  data source behind an interface.
- **Stored per bar:** raw OHLCV, plus dividends and splits as separate
  event series. **Why:** indicators may use adjusted prices, but fills,
  stops and cash must use the raw prices that actually traded. Dividends
  are paid into cash in the simulation, so buy-and-hold gets its full
  return.
- **Calendar:** London Stock Exchange sessions (`exchange_calendars`,
  "XLON") for detecting gaps and stale data.
- **Validation (bars that fail are flagged; entries are blocked on flagged
  bars):**
  - Quote unit is checked and normalised (GBp vs GBP), including
    single-bar 100× jumps
  - Stray prices are dropped: zero-volume bars more than 20% away from
    the nearest real trade on both sides. Found in real EQQQ data, where
    dollar prices (1.51–1.66×) were mixed into the sterling series for
    runs of up to 22 days.
  - High ≥ max(open, close) and low ≤ min(open, close); no non-positive
    prices
  - Missing trading days, zero-volume days, and returns larger than a
    threshold are reported
- **Research universe (initial):** four broad, liquid, GBP-traded LSE
  ETFs with long histories, covering the S&P 500, FTSE 100, Nasdaq-100
  and FTSE All-World. Exact tickers are confirmed in the data step.
  - A long-history US ETF (for example SPY) is used **for robustness
    checks only**. UK retail investors generally cannot buy US-domiciled
    ETFs, but its 30+ years of history test the idea over more market
    regimes.
- **Live universe (initial):** one ETF. **Why:** a small account can hold
  one position. More instruments only produce signals you can't fund. The
  first four are highly correlated, so they diversify less than they
  appear to.
- **Known bias:** the universe is chosen with hindsight (these ETFs exist
  and did well). This is noted in every report.

## 10. Backtesting and evaluation

### Look-ahead safeguards
- The strategy sees a read-only history view that ends at the current bar
- Fills happen at the next bar's open (section 7)
- Indicators have warm-up periods; no signals before warm-up completes
- A dedicated test plants an extreme price at bar t+1 and asserts that
  every decision up to bar t is unchanged

### Cash flows
- Scheduled contributions (default £100 on the first trading day of each
  month) are applied identically to the strategy and the benchmark.
- Returns are **time-weighted** (TWR). **Why:** with deposits, simple
  equity growth counts your own deposits as profit.

### Metrics (reported for strategy and benchmark)
Annualised return (TWR), annualised volatility, **Sharpe ratio (primary)**,
Sortino, max drawdown, Calmar, time in market, number of trades, win rate,
average trade return, turnover, total costs paid in £ and as % of return.
Sharpe uses daily returns, a risk-free rate of 0 and annualisation by √252.
Uninvested cash earns 0% by default (conservative), configurable.

### Data splits
| Period | Use |
|---|---|
| Start of data → end 2018 | Tuning |
| 2019 → end 2023 | Validation |
| 2024 → latest | Final holdout: run **once**, after all choices are frozen |

### Go-live gate (all must pass, on validation and holdout, after costs)
1. Strategy Sharpe > buy-and-hold Sharpe for the same ETF
2. Strategy max drawdown ≤ buy-and-hold max drawdown
3. At least 30 trades in the evaluation period (may be pooled across the
   research universe, but the live ETF must not be negative on its own)
4. The median Sharpe across neighbouring parameter sets also beats
   buy-and-hold
5. Still passes with all costs doubled
6. Passes at the real account size (minimum fees included)
7. Paper trading for at least 3 months: fills and costs within tolerance
   of the model, and no reconciliation breaks

This gate is necessary, not sufficient. 30 trades is still a small sample.
Reports also show a bootstrap confidence interval for the Sharpe ratio.

### Additional reports
- **Minimum viable account size:** the smallest starting capital at which
  the strategy still passes gates 1–2 after costs, for each cost preset.
- **Stop-loss cost:** results with and without the catastrophe stop.

## 11. Logging, operations and security

- **Events:** structured JSON Lines, one event per signal, risk decision,
  order, fill, cash flow and halt change, with timestamps and IDs. Human-
  readable logs go to the console. Backtest runs write their own event file
  plus a copy of the config used.
- **Run schedule (paper/live):** after the close (~17:00 UK), fetch data,
  compute signals and log planned orders. Before or at the open, submit.
  Scheduled with the operating system's scheduler. A missed run triggers
  the heartbeat alert.
- **Secrets:** environment variables or a git-ignored `.env` file only.
  Never in config files or logs.
- **Broker connection:** API on localhost only. During early paper trading,
  enable the broker's read-only API mode where available. Where the broker
  supports account-level order-size limits, set them as a second safeguard
  outside the code.

## 12. Phases

Each phase has exit criteria. The next phase starts only when I ask.

1. **Data and backtesting.** Data download, cache and validation;
   indicators; cost model; portfolio with dividends and contributions;
   risk manager and sizing; simulated broker; engine; buy-and-hold, MA
   crossover and mean reversion; metrics and comparison report; CLI.
   *Exit:* buy-and-hold through the engine matches an independent
   calculation; the MA crossover runs end to end; the risk manager and
   sizing are fully tested; the mean-reversion strategy is evaluated on
   tuning and validation periods.
2. **Robustness research.** Parameter-neighbourhood grids, walk-forward
   analysis, the long-history robustness check, cost stress, minimum
   account size, and a bootstrap Sharpe confidence interval.
   *Exit:* a written go/no-go against gates 1–6, and the holdout run once.
3. **Alerts, scheduling and broker paper trading.** Broker adapter,
   reconciliation, Telegram alerts and commands, heartbeat. *Exit:* a full
   week of unattended paper runs with no manual intervention.
4. **Paper trading period.** At least 3 months. Compare paper fills and
   costs with what the backtest says for the same period. *Exit:* gate 7.
5. **Small live trading.** Capital capped in config; risk limits tightened
   for the first month. *Exit:* review after 3 months.
6. **Extensions.** Hourly bars (including the with/without-overnight
   test), future candidate strategies, more alert channels.

## 13. Open decisions

| Decision | Needed by | Notes |
|---|---|---|
| Broker for live: IBKR or Trading 212 | Phase 3 | IBKR: full order types (opening auction, resting stops), realistic paper account, but a £1+ minimum per order and, in an ISA, a £3/month minimum activity fee. Trading 212: no commission and an API with a demo environment, but live API orders are market-only, so stops must be bot-checked. The Phase 2 minimum-account-size report should inform this. |
| Account type for the bot | Phase 5 | Recommendation: a separate general account, not the existing long-term ISA. At this capital, gains are likely to stay well within the annual CGT exemption, so an ISA adds little tax benefit, and a bot bug should never be able to touch long-term savings. Revisit if capital grows. |
| Which single ETF goes live | Phase 5 | Decided by the Phase 2 results, not in advance |
