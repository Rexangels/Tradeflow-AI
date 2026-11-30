# TradeFlow AI — Profitability & Validation Execution Plan

> **Core Principle:** Good risk management prevents blowups, **it does not create positive expectancy by itself**. No pair, timeframe, or strategy receives real capital until it passes out-of-sample backtest gates **and** 50+ live demo trades with positive net expectancy after real broker friction.

---

## 1. Honest Baseline Audit (Where We Are Today)

### What Is Already Strong (Keep)
- **Fail-closed Risk Manager** (`risk_manager.py`): Mandatory stop-loss, floor-rounded lot sizing (never upscales risk to meet broker minimums), correlated USD directional cap, daily loss circuit breaker, and daily profit target lock (`pause_entries` / `close_all_and_lock`).
- **Execution Cost & Macro Guardrails**: Spread-to-SL ratio filter, rollover/weekend session filter, economic news shield, and immutable `initial_stop_loss` for accurate R-multiple / MFE / MAE math.
- **Backtest-to-Live Parity**: `trend_breakout.py` runs identical deterministic rules in both backtesting and live scanning.

### What Must Change to Reach Consistent Profitability
1. **Stop relying on 5–15 day 15m backtests**: 500–1,500 bars of 15m data is a single short-term market regime. Every strategy must be audited over **6–24 months** (minimum **100+ out-of-sample trades**).
2. **Reduce friction drag by moving up in timeframe & specializing**: Tight 15m FX stops (10–15 pips) lose 10–20% of risk to spread + slippage on every entry. Prioritize **1H / 4H** on higher-follow-through instruments (`XAU/USD`, `USD/JPY`, `BTC/USD`, `ETH/USD`, and verified session breakouts).
3. **Use the LLM (Gemini) as a copilot, not an alpha engine**: All entry/exit edge must live in deterministic, testable rules—not LLM intuition.
4. **Harden local execution stability**: Enable SQLite WAL mode (`PRAGMA journal_mode=WAL`) so concurrent UI, guardian loop, and scanner writes never hit `database table is locked`.
5. **Audit real Demo fills before touching real capital**: Measure real slippage, win rate, expectancy, MFE/MAE, and whether `+1R breakeven` helps or gets wicked out early.

---

## 2. Capital Graduation Gates (Strict)

| Stage | Requirement | Pass Criteria | If Failed |
| :--- | :--- | :--- | :--- |
| **Gate 1: Deep Backtest Audit** (`audit_strategy_edge`) | 1H / 4H history (1,500–3,000+ bars, 6–24 months) with realistic spread + slippage | Trades ≥ 40 (ideally 100+), Profit Factor ≥ 1.25, Expectancy > +0.10R, Max DD ≤ 15%, Walk-forward OOS positive | **KILL** pair/timeframe — do not overfit parameters |
| **Gate 2: Live Demo Data Collection** (`audit_demo_journal`) | Minimum **50 closed demo trades** on Exness Demo | Net P&L > \$0, Profit Factor ≥ 1.20, Expectancy > +0.08R, live fills match backtest within ~20% | Cut losing pairs/triggers/sessions, re-test |
| **Gate 3: Micro Live Validation** | Small live capital (`TRADEFLOW_MICRO_ACCOUNT_MODE=true`, 1% max risk, 1 max position, 2% daily loss cap) | 30+ live trades with stable execution & positive expectancy | Return to Demo |
| **Gate 4: Scale & 24/7 Hosting** | Windows VPS (Exness free VPS at \$500+ balance or dedicated VPS) or native REST broker on cloud | 99.9% uptime, automated daily journal review | — |

---

## 3. Operational Workflow (Weekly Loop)

### Step A — Run Multi-Month Out-of-Sample Edge Audit
```bash
python backend/manage.py audit_strategy_edge --symbols XAU/USD,USD/JPY,EUR/USD,GBP/USD,BTC/USD,ETH/USD --timeframes 1h,4h --bars 2000
```
- Compares every `(symbol, timeframe)` with `+1R breakeven ON` vs `OFF`.
- Outputs a ranked `PASS / MARGINAL / KILL` leaderboard and saves a report to `docs/edge_audit_latest.md`.
- **Rule:** Enable auto-trading **only** on `PASS` pairs/timeframes.

### Step B — Collect & Audit Live Demo Trades
```bash
python backend/manage.py audit_demo_journal
```
- Tracks progress toward the **50-trade Demo Gate**.
- Breaks down live demo performance by:
  - **Symbol** (which pairs actually pay after Exness spread/slippage)
  - **Regime** (`trending` vs `ranging` vs `volatile`)
  - **Session** (`London`, `New York`, `Asian`)
  - **Exit Reason** (checks if `breakeven` stops are getting wicked out before TP)

### Step C — Next Strategy Upgrades (Once Demo Baseline Is Logged)
1. **Session Liquidity Sweep / Opening Range Breakout** (London & NY open) for FX majors.
2. **Mean-Reversion Playbook** gated strictly to `ranging` regimes (so the bot doesn't sit idle or take false breakouts in sideways markets).
3. **Volatility Contraction Breakout (BB/Keltner Squeeze)** for `XAU/USD` and `BTC/USD` on 1H/4H.
