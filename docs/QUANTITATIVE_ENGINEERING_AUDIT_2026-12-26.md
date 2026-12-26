# TradeFlow AI — Quantitative Research and Engineering Audit

**Audit date:** 26 December 2026  
**Baseline:** [`677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f`](https://github.com/Rexangels/Tradeflow-AI/commit/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f) (30 November 2026)  
**Status:** Historical baseline; remediation verification pending  
**Scope:** Read-only source and CI review, with isolated offline correctness probes.

> The owner reports that subsequent local changes address some findings but have not yet been pushed. No finding is asserted to persist in those unreviewed changes. Keep the baseline intact, then record the new revision, evidence and disposition for each finding. Do not interpret this audit as trading authorization or proof that a strategy is profitable.

## 1. Executive summary

TradeFlow has a substantial research platform: Django/React, market data, content-addressed snapshots, deterministic strategies, backtests, regime and feature engines, persistent paper trading, broker adapters, risk controls and a research screener. Its central blocker is not the absence of AI: it is the absence of independently reproduced, statistically defensible net alpha under realistic execution.

The baseline simulation has reproducible event-ordering and fill-price defects; the promotion gates can overstate evidence; quantity conversion and broker lifecycle issues threaten capital safety. Fix financial correctness before tuning strategy parameters. Keep live automation disabled until independent research and operational acceptance gates pass.

**Severity convention:** P0 = blocks trustworthy research or capital safety; P1 = material validity or reliability weakness; P2 = important capability improvement.  
**Evidence convention:** Reproduced = isolated offline probe; Source = directly inspected implementation; Risk = inferred failure mode requiring targeted verification; Reported = repository performance or CI evidence, not independently re-run.  
**Remediation state:** All findings are *pending re-verification* against the owner's forthcoming commit, not necessarily still open.

## 2. Existing performance evidence

The [committed edge audit](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/docs/edge_audit_latest.md) reports 16 experiments: four instruments × two timeframes × two breakeven configurations, 1,500 requested bars, $1,000 starting simulation balance, 1% planned risk per trade. Its criteria were ≥40 trades, PF ≥1.25, positive return and max drawdown ≤15%.

| Verdict | Symbol | TF | +1R BE | Trades | Win % | PF | Return % | Max DD % | Walk-forward |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| PASS | XAU/USD | 1h | OFF | 79 | 46.8 | 1.67 | +19.97 | 6.75 | pass |
| PASS | XAU/USD | 1h | ON | 110 | 30.0 | 1.27 | +8.68 | 7.70 | pass |
| MARGINAL | XAU/USD | 4h | OFF | 113 | 39.8 | 1.24 | +18.11 | 15.17 | pass |
| MARGINAL | EUR/USD | 1h | OFF | 87 | 40.2 | 1.15 | +1.16 | 1.79 | pass |
| MARGINAL | XAU/USD | 4h | ON | 142 | 29.6 | 1.08 | +5.93 | 18.12 | pass |
| MARGINAL | GBP/USD | 1h | OFF | 77 | 39.0 | 1.06 | +0.44 | 1.70 | pass |
| KILL | EUR/USD | 1h | ON | 112 | 28.6 | 1.01 | +0.10 | 1.91 | pass |
| KILL | EUR/USD | 4h | OFF | 110 | 32.7 | 0.86 | -3.03 | 8.31 | pass |
| KILL | GBP/USD | 1h | ON | 116 | 23.3 | 0.83 | -1.44 | 2.15 | pass |
| KILL | USD/JPY | 4h | OFF | 83 | 31.3 | 0.73 | -5.48 | 7.82 | mixed |
| KILL | EUR/USD | 4h | ON | 136 | 22.1 | 0.68 | -7.05 | 10.26 | pass |
| KILL | USD/JPY | 1h | OFF | 96 | 26.0 | 0.63 | -5.12 | 6.83 | mixed |
| KILL | USD/JPY | 4h | ON | 97 | 20.6 | 0.57 | -8.99 | 10.71 | mixed |
| KILL | GBP/USD | 4h | OFF | 85 | 24.7 | 0.55 | -9.85 | 12.83 | pass |
| KILL | USD/JPY | 1h | ON | 117 | 19.7 | 0.53 | -6.72 | 8.40 | mixed |
| KILL | GBP/USD | 4h | ON | 118 | 15.3 | 0.43 | -13.46 | 15.48 | pass |

**Interpretation:** 2/16 passed (12.5%), 4/16 marginal, 10/16 failed. Gold H1 without breakeven is a candidate for retesting, not a recommended live trade. Its reported $1,199.70 ending balance, PF 1.67 and 6.75% drawdown are unverified. The breakeven variant was 11.29 percentage points worse, but execution defects prevent causal attribution. A 1,500-hour series represents 62.5 days of continuous intervals (about 12.5 five-day trading weeks, excluding gaps); it is inadequate evidence across market cycles. Selection among 16 trials introduces bias. The report does not include the complete immutable dataset, dates, instrument specification, configuration, raw ledger or confidence intervals needed for independent replication.

## 3. P0 findings and acceptance tests

| ID | Baseline finding | Evidence and reference | Required verification on updated revision |
|---|---|---|---|
| P0-01 | Entry-candle stop/target handling is skipped: existing positions are processed before new entries. | Reproduced. [backtests.py L457–655](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py#L457-L655). | Force next-open entry at 100, stop 98, entry-bar low 95; stop must execute on that bar. Mirror for targets and shorts. |
| P0-02 | Intrabar stop/target exit can be followed by a new fill at that same candle's earlier open. | Reproduced. [backtests.py L498–584](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py#L498-L584), [strategy_screener.py L317–369](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/strategy_screener.py#L317-L369). | Assert strictly causal event sequence, no retroactive fills; test both engines and all playbooks. |
| P0-03 | Stop fills at the stop level even when the entire next candle gaps past it. | Reproduced. [backtests.py L469–485](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py#L469-L485). | Long stop 98; next open 90/high 91; prohibit fill at 98. Test adverse gaps, target limits and side-specific costs. |
| P0-04 | FX P&L and notional use quote-price differences as account-currency dollars; spot/CFD proxy omits proper contract, tick, conversion and margin rules. | Source. [backtests.py L498–512, L594–620](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py#L498-L620). | Reconcile USD/JPY, EUR/GBP, XAU/USD and crypto against broker-specific worked examples in account currency; cover cent accounts. |
| P0-06 | Walk-forward verdict can pass a losing strategy when it beats a more negative benchmark. Test slices overlap, warm-up is reset. | Reproduced. [backtests.py L852–972](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py#L852-L972). | Negative net test return cannot pass; non-overlapping test folds, causal warm-up from prior history, trade count and net expectancy checks. |
| P0-07 | Edge audit ignores walk-forward verdict in PASS decision. Screener ranks candidates on the purportedly locked OOS set and allows five OOS trades. | Source. [audit_strategy_edge.py L15–20](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/management/commands/audit_strategy_edge.py#L15-L20), [L115–136](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/management/commands/audit_strategy_edge.py#L115-L136), [strategy_screener.py L459–519](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/strategy_screener.py#L459-L519). | Require independently held-out positive expectancy, documented sample adequacy, frozen configs and mandatory promotion criteria; never rank on final lockbox. |
| P0-10 | Ambiguous numeric quantities and inconsistent gold/crypto classification across risk and routing can mis-size MT5 exposure. | Source/risk. [risk_manager.py L104–153](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/risk_manager.py#L104-L153), [L423–486](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/risk_manager.py#L423-L486), [order_execution.py L200–232](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/order_execution.py#L200-L232). | Typed units, native instrument metadata, account currency, broker volume step and margin; validate final normalized request and risk. Hypothetical 1 ounce vs 1 lot of 100 ounces illustrates 100× possible mismatch; actual broker specifications not verified. |
| P0-11 | Research approval is not enforced by autonomous scanner/agent execution. | Source. [scan_markets.py L124–173](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/management/commands/scan_markets.py#L124-L173), [ai_orchestrator.py L293–324](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/ai_orchestrator.py#L293-L324). | Unapproved strategy version, instrument, timeframe or parameter hash cannot route; manual orders remain explicitly classified and risk-controlled. |
| P0-12 | Authenticated manual endpoint exposes risk bypass; session authentication disables CSRF enforcement. | Source. [forex_views.py L286–314](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/forex_views.py#L286-L314), [authentication.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/authentication.py). | Mandatory independent risk approval on all new exposure paths; enforce CSRF/session security and test negative cases. |
| P0-13 | Broker reconciliation incomplete: submitted/accepted orders treated as open; estimates substituted for fills; symbol-wide closes can update unrelated quantities; partial MT5 results not distinguished; protection not independently verified. | Source/risk. [order_execution.py L323–362](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/order_execution.py#L323-L362), [L517–578](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/order_execution.py#L517-L578), [mt5_client.py L389–410](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/mt5_client.py#L389-L410). | Durable lifecycle for intent, submission, acknowledgment, fills, positions and close; idempotency, partial-fill handling, restart/reconciliation and post-fill protection verification. |

### Offline probe evidence

The original audit ran actual extracted simulator/verdict functions with isolated synthetic fixtures and stubbed deterministic signals; no Django runtime, external market data or broker access was involved.

- Entry bar low 95 with buy at 100 and stop 98: entry remained open; stop recorded on next iteration.
- Next candle stop at 98 followed by re-entry at opening price 100, despite the intrabar exit occurring later.
- Gap candle opened at 90, high 91: simulator returned exit 98.
- Walk-forward verdict function returned `pass` for average excess return 1%, benchmark beat rate 100%, profitable-window rate 0%.
- 1,500 bars, train 750, test 300: start indices [0, 300, 450]; final test windows overlap by 150 bars.
- One $25 winning trade/no losses yielded PF 25 rather than explicitly undefined or insufficient evidence.

These are correctness probes, not performance results. Reproduce with automated regression tests before marking fixed.

## 4. Additional statistical and execution weaknesses

| ID | Finding | Required action |
|---|---|---|
| P1-05a | Legacy EMA/mean reversion use completed signal close as fill; intrabar MFE/MAE may include post-exit movements. | Next tradable price; timestamp-aware excursions; conservative ambiguity rules. |
| P1-05b | Resampling groups by bar count instead of clock boundaries; 15m proxy and H1/H4 live strategy differ. | Align actual venue/session bar boundaries; compare exact decision and order sequence in replay vs live scanner. |
| P1-05c | Fixed spread/slippage, missing gap/financing modeling; exceptions skip position management; fast screener drops final open positions; engines use different leverage. | Unified replay/adapters, independent position management, explicit terminal liquidation/mark policy, instrument-native fees and cost stress. |
| P1-08 | Short datasets, multiple trial selection, no demonstrably untouched final holdout or experiment ledger. | Pre-register hypotheses, multiple-comparison/selection-bias diagnostics, multi-year data, independent test and uncertainty. |
| P1-09a | Continuous-market Sharpe annualization for FX; no-loss PF returns gross profit dollars; initial equity excluded from drawdown peak; dollar expectancy not normalized. | Correct calendar, PF undefined when appropriate, initial equity and full curve, net R/return measures. |
| P1-09b | Monte Carlo resamples individual dollar profits; sensitivity skipped above 600 bars. | Dependence-aware block bootstrap, drawdown paths, normalized risk, parameter perturbations on meaningful samples. |

References: [backtests.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/backtests.py), [strategy_screener.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/strategy_screener.py).

## 5. Strategy, feature and regime research

### Inventory

- Legacy engine: EMA9/21 crossover and Bollinger/RSI mean reversion; advisory regime declarations are not enforced.
- Trend-breakout-v1: EMA/RSI/MACD momentum, pullback rejection and Donchian breakout, ATR-based stop/target, top-down alignment.
- Screener: trend pullback, Donchian-20 breakout, London/NY Asian-box breakout and range mean reversion, each separately scored in a faster simulator.
- Experimental logistic regression: chronological splits and horizon gaps, normalization on training data, triple-barrier-inspired labels, validation parameter selection.

**Strength:** [feature_engine.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/feature_engine.py) uses causal rolling calculations, explicit warm-up, versioning, finite-value validation and optional explicit spread. [regime_classifier.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/regime_classifier.py) compares current volatility to prior observations and exposes abstention/liquidity status.

**P1-14:** Multiple indicator implementations and three regime paths (research classifier, trading regime, screener) use different thresholds/history. Trend scoring truncates EMA200 lookback before sufficient history. Screener derives instrument classification from final dataset price, which can change earlier calculations. Standardize feature, warm-up and regime inputs; test prefix invariance and timestamp alignment on all engines.

**P1-15:** Rule confidence/confluence scores are not calibrated probabilities. Regime labels describe market state, not expected trade profitability. No real human-reviewed regime dataset was documented; liquidity is not assessed. Validate classification agreement and, separately, incremental net expectancy after regime conditioning and costs. No need to add complexity unless it improves prospective outcomes.

**P1-16:** Logistic regression labels predominantly long outcomes; low long probability does not establish short alpha. Labels assume close entry and simplified costs; predictions for the latest labeled sample lag current candles by the forecast horizon. Separate live feature generation from label construction, calibrate probabilities, use proper bid/ask entry and execution outcomes, validate long and short hypotheses independently. Retain model as benchmark until demonstrated useful.

References: [strategy_registry.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/strategy_registry.py), [trend_breakout.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/trend_breakout.py), [regime.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/regime.py), [market regime documentation](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/docs/MARKET_REGIME_CLASSIFICATION.md), [model_analysis.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/model_analysis.py).

## 6. Market data

Preserve strict market data mode, source tags, completed MT5 candle retrieval, SHA-256 snapshots, finite-value and OHLC validation, and gap/freshness diagnostics.

| ID | Baseline concern | Verification |
|---|---|---|
| P1-17a | Cache lacks provider key, quote fallback uses candle-derived estimates, historical MT5 spread discarded. | Provider/instrument/venue-aware cache and exact provenance; native bid/ask and spread time series; reject non-executable quote in routing. |
| P1-17b | Alpaca retrieval lacks explicit pagination/completed-bar filtering; gaps and freshness mainly diagnostic; duplicate weaker backtest validator allows malformed or unknown/mixed-source data. | Complete, immutable date-ranged data, calendar-aware validation, canonical validator, prohibit unverified research promotion. |
| P1-17c | Calendar provider failure constructs simulated events consumed by news shield. | Explicit unavailable/stale state; fail closed for new exposure; replay point-in-time real event calendars. |

References: [market_data.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/market_data.py), [market_data_quality.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/market_data_quality.py), [market_data_snapshots.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/market_data_snapshots.py), [economic_calendar.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/economic_calendar.py).

## 7. Risk, broker and paper operations

Preserve rejection of disconnected accounts in the final assessment, volume rounding down at gateway, protective-order rejection without naked fallback, immutable initial stop, MT5 closed-trade synchronization, session filters and daily loss gates. Verify these as integrated behaviors rather than assume they hold in every path.

- **P1-18:** Sizing helper still falls back to fabricated $500 equity and minimum positive quantities; spread-check exceptions ignored; daily loss uses current equity instead of broker-day baseline and journal records may mix accounts/modes; correlation cap counts positions instead of worst-case portfolio exposure. Replace with verified account and instrument inputs, fail-closed rules, aggregate risk and account-isolated equity ledger.
- **P1-19:** In-process thread is not a distributed singleton; cached auto-trade config can remain active after config-read failure; simultaneous scan/API orders can race. Use durable leases/idempotency, atomic risk reservations and explicit stop state. Reconcile broker state before allowing new orders.
- **P1-20:** Paper is long-only spot, not a faithful FX/CFD broker model. Fixed costs, missing short/margin/stop/target/funding/partial-fill behavior; entry fees reduce cash but are not incorporated in realized sell P&L; account-level concurrency and kill-switch reduction semantics require testing. Use common lifecycle and ledger, realistic broker-specific adapter and account locking; allow safe risk-reducing actions.
- **P1-21:** Demo audit defaults to all modes, can mix manual and automated trades, and uses net P&L/PF rather than the documented R expectancy and fill-divergence gates. Require broker-confirmed fills, account/strategy/version isolation, fees/swaps, immutable initial risk and statistically adequate forward evidence. Exclude estimated or incomplete fills.

References: [risk_manager.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/risk_manager.py), [trading_bot.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/trading_bot.py), [paper_trading.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/paper_trading.py), [trade_monitor.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/trade_monitor.py), [alpaca_client.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/services/alpaca_client.py), [audit_demo_journal.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/management/commands/audit_demo_journal.py).

## 8. Test suite and CI

[GitHub Actions run #77](https://github.com/Rexangels/Tradeflow-AI/actions/runs/46394986978) for audited SHA: backend system checks, migration check and **161 tests passed**; frontend type-check **failed** with TS2300 duplicate identifier `api` in `backtests-page.tsx` lines 20–21; frontend tests/build skipped.

A passing implementation suite is not proof of financially correct behavior. The test called `test_next_bar_execution_no_lookahead` only checks strategy version in descriptions rather than chronological execution. See [test_trend_backtest.py](https://github.com/Rexangels/Tradeflow-AI/blob/677bb3fd93fbf9fc1a4b13eea7a523e707b1d05f/backend/platform_api/tests/test_trend_backtest.py). The full Django suite was not rerun locally because its dependency was unavailable. No claim is made about unpublished changes.

### Required regression suite

- [ ] Entry-bar stops and targets, long and short; both-hit ambiguity.
- [ ] No retroactive fills; opposite-signal open exit ordering.
- [ ] Gap fills; correct bid/ask, spread, slippage, fees and swaps.
- [ ] FX conversion, gold/crypto contract sizing, cent accounts, margin and minimum volume.
- [ ] Identical canonical indicators, regime, strategy and event inputs across replay and scanner.
- [ ] Causal features and aligned higher-timeframe bars across holidays and gaps.
- [ ] Non-overlapping walk-forward test partitions and chronological warm-up.
- [ ] Positive out-of-sample expectancy and frozen approval gating; no test-set selection.
- [ ] Broker partial fill, reject/cancel, lost response, crash recovery and duplicate order prevention.
- [ ] Mandatory protection and post-fill verification; stale data, missing calendar and invalid quote fail closed.
- [ ] Non-bypassable risk controls, CSRF and portfolio exposure/concurrency.
- [ ] Paper/live accounting parity including costs; verified-only demo journal.
- [ ] Full backend, frontend tests and production build green.

## 9. Target quantitative architecture

Use one causal market-data and feature pipeline, independently testable strategy modules and a single event-driven order lifecycle. Preserve Django/React. Implement historical replay, simulated paper/demo and broker adapters behind the same contract. Separate research from deployment.

```mermaid
flowchart TD
  D[Versioned market data warehouse] --> F[Canonical features and regime]
  F --> H[Hypothesis registry and experiments]
  H --> V[Independent statistical validation]
  V -->|Rejected| H
  V -->|Human-approved candidate| P[Versioned strategy approval and portfolio]
  P --> R[Mandatory independent risk guardian]
  R --> E[Unified execution lifecycle]
  E --> B[Historical replay]
  E --> S[Paper and demo]
  E --> L[Broker adapter]
  B --> J[Event and reconciliation ledger]
  S --> J
  L --> J
  J --> H
```

Research agent may propose hypotheses, design bounded experiments, compare benchmarks, review failure conditions and record all outcomes. It may not promote or deploy strategies, override risk, or repeatedly query the final holdout. Use deterministic validation and operator approval.

### Missing alpha research capabilities

Prioritize time-series momentum, volatility compression/expansion, session breakout and regime-conditioned range mean reversion as testable hypotheses using available data. Next investigate cross-asset momentum, statistical arbitrage, carry/funding and, only with appropriate data, order-flow imbalance. Develop opportunity scoring from expected net R, uncertainty, cost and portfolio exposure; measure correlation, marginal diversification, strategy decay, abstention and capacity. Every research experiment must include null/simple benchmarks, economic rationale, complete configuration, dataset ID, costs, source commit and all trial outcomes (including failures).

## 10. Prioritized roadmap and graduation criteria

Timelines are estimates, not promises of profitability. Fixes already present in local changes can be credited only after evidence is reviewed.

| Stage | Work | Exit condition |
|---|---|---|
| P0 — Weeks 1–2 | Correct simulator ordering, gaps and accounting; typed broker units; non-bypassable risk and approval; fix CI; add regression probes. | All financial-correctness and safety invariants pass. |
| P1 — Weeks 3–4 | Canonical features/regimes, long data history and reproducible snapshots, cost/contract models, experiment registry, disjoint validation partitions. | Same inputs reproduce results independently. |
| P2 — Weeks 5–8 | Re-audit existing strategies; freeze gold hypothesis, evaluate trigger families and BE variants; multiple-testing adjustment, cost and parameter stress, confidence intervals. | At least one frozen candidate has positive independently held-out net expectancy, appropriate uncertainty evidence and acceptable drawdown. |
| P3 — Weeks 9–12 | Opportunity scoring, portfolio risk, versioned approvals, durable order/fill state, failure recovery and kill switches. | Unapproved strategy cannot route; all order/position transitions reconcile under faults. |
| P4 — Months 4–6+ | Demo/shadow execution, expected-vs-actual fills, costs, risk and regime monitoring, independent review. | Sufficient forward evidence and operational acceptance; explicit approval required for any future live deployment. |

### Proposed research gates (subject to preregistration)

- Positive net out-of-sample expectancy with uncertainty assessed; out-of-sample PF ≥1.25 only with adequate loss/trade sample.
- Risk-adjusted performance positive after selection bias assessment; drawdown within predefined strategy risk budget.
- Prefer multi-year multi-regime history; determine sample adequacy from independence/dependence and confidence, not a fixed trade count.
- Positive net expectancy under justified elevated cost assumptions, parameter perturbations and market stress.
- Forward demo/shadow evaluation at least 90 days, longer when trade count or regime diversity is insufficient. Compare fills, costs and R-multiples with simulation.
- No unresolved P0 defects or unreconciled orders; strategy/instrument/parameter hash approved by a human. No automatic promotion. No guarantee of future returns.

## 11. Re-verification after owner's unpublished changes are pushed

1. Record new commit SHA and compare baseline to new revision (including tests, migration and config changes). Do not assume a claimed fix is verified.
2. Map each finding ID in this document to changed functions/tests and identify newly introduced risks.
3. Re-run the offline probes and full backend/frontend CI; run mocked/sandbox broker lifecycle tests without placing live orders.
4. On the same frozen historical dataset, compare **old versus corrected** trade ledger and metrics (if original dataset is available). Explain differences, especially gold H1 results. If unavailable, record that limitation and create a new immutable experiment.
5. Reserve independent untouched historical periods before strategy selection. Design cost/margin stress cases and report research metrics with uncertainty.
6. Update this tracker with PR/commit links, exact commands, data/config IDs, test evidence and disposition. Publish a separate follow-up audit rather than overwrite historical baseline observations.

| Finding group | Re-verification status | Fix SHA / PR | Evidence |
|---|---|---|---|
| P0-01–04 — simulator | Pending new code | — | — |
| P0-06–07 — validation gates | Pending new code | — | — |
| P0-10–13 — execution and risk | Pending new code | — | — |
| P1-05, P1-08–09 — backtest/statistics | Pending new code | — | — |
| P1-14–16 — features/regimes/model | Pending new code | — | — |
| P1-17 — market data | Pending new code | — | — |
| P1-18–21 — risk, paper and demo | Pending new code | — | — |
| CI and regression suite | Pending new code | — | — |
| Independent profitability | Not established | — | Original data and ledger not reviewed |

Disposition values: `pending`, `fixed-verified`, `partially-fixed`, `still-reproducible`, `not-applicable`, `unable-to-verify`. A code change without a passing test or equivalent reproducible evidence is not `fixed-verified`.

## 12. Conclusion and limitations

TradeFlow's strongest opportunity is to become a disciplined quantitative research laboratory first, an autonomous execution system second. The reported gold result is worth investigating, but it cannot be treated as a validated edge yet. Repair the simulator, freeze the research hypothesis, obtain trustworthy execution evidence and then test it independently.

This audit reviewed the baseline source, test files, documentation and CI results. Isolated offline synthetic probes verified selected defects. Historical strategy performance was not independently reproduced because its original dataset and trade ledger were not available; no live broker testing occurred. No application files were modified during the audit. Subsequent owner-local changes are outside the audit scope until pushed and independently reviewed.
