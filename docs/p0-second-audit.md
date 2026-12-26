# TradeFlow quantitative engineering audit, round two

**26 December 2026 · Offline verification · Automatic routing remains unapproved**

Implementation reviewed: `334d1d5ba24da08c94aba8f73326c8eee7b6957c` on `fix/quant-p0-2026-12-26`. The work started at `c7db52f`. The [original audit](https://github.com/Rexangels/Tradeflow-AI/blob/6de4967/docs/QUANTITATIVE_ENGINEERING_AUDIT_2026-12-26.md) describes `677bb3f`. The [change log](p0-change-log.md) maps fixes and rationale to regression tests. This was a follow-up by the implementing agent. Independent review is still pending.

## Decision

Neither gold configuration passes the revised research requirements. Both corrected profit factors are below 1.25. The higher-cost breakeven variant loses money. These dates were already studied, so no run here can count as fresh validation. No live or demo orders were submitted for verification.

## Same-data comparison

A local MT5-tagged XAU/USD H1 cache held 1,500 bars from 2026-08-28 14:00 through 2026-11-30 02:00 UTC. The cache was saved on 30 November at 08:56, shortly before the historical report. The original report did not pin a data hash. Replaying the original engine reproduced all five published metrics in both rows to their displayed precision. This is strong evidence of a match, though it cannot prove byte identity with an unrecorded input.

| Engine | Breakeven | Trades | Win rate | Profit factor | Return | Max drawdown | Entry-bar exits | Same-bar reentries |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 677bb3f | Off | 79 | 46.84% | 1.6711 | +19.97% | 6.75% | 0 | 49 |
| 334d1d5 | Off | 68 | 36.76% | 1.1590 | +4.49% | 6.70% | 8 | 0 |
| Higher costs | Off | 68 | 36.76% | 1.0509 | +1.51% | 8.62% | 8 | 0 |
| 677bb3f | On | 110 | 30.00% | 1.2656 | +8.68% | 7.70% | 0 | 71 |
| 334d1d5 | On | 85 | 28.24% | 1.1138 | +3.07% | 5.46% | 9 | 0 |
| Higher costs | On | 84 | 27.38% | 0.9371 | −1.81% | 9.15% | 9 | 0 |

The original engine closed a short at 4359.6512 on 8 September at 18:00 UTC and opened another at 4388.832 on that same bar. The corrected engine cannot go back to that open. On 10 September at 13:00 UTC the corrected ledger opened a short at 4338.859 and stopped out at 4369.4599 within the hour, recording a loss of $6.7888. This is the type of loss the old ordering skipped. Changing one exit changes later eligibility and sizes, so the return difference cannot be allocated to any single fix.

Both engines used $1,000 starting balance, 1% risk, 95% notional cap, 1.5 ATR stop, 2R target, all sessions, zero commission, 0.01% slippage per side and the engine’s default 1.2 price-unit spread. The stress case used a 2.4 spread, 0.02% slippage and 0.01% fee per side. No historical bid/ask stream, swap schedule or broker lot constraints were assumed for this comparison. These are illustrative continuous-unit results. Broker-valid minimum lots may preclude some or all trades. Test P0-04 separately exercises a hypothetical 100-unit, 5%-margin contract. P0-10 tests denial when required margin exceeds free margin.

### Uncertainty and validation

The corrected engine’s three non-overlapping test folds returned +2.73%, −3.86%, +8.62% with breakeven off and +2.71%, −3.15%, +7.45% with it on. The walk-forward subcheck passed with 40 and 50 closed trades respectively. A walk-forward pass alone does not meet the full gate. Older windows overlap and cannot be compared as independent replications.

| Corrected run | Mean USD per closed trade | Illustrative 95% resampling range |
| --- | ---: | ---: |
| Off | 0.661 | −1.682 to 3.221 |
| On | 0.362 | −1.382 to 2.400 |
| Higher costs, off | 0.222 | −2.078 to 2.744 |
| Higher costs, on | −0.216 | −1.938 to 1.764 |

All four ranges include zero. For each ledger, restart Python Random at seed 26 and make 5,000 circular block draws. Each draw concatenates five-trade blocks beginning at uniformly sampled trade indices until it has the original number of trades, trims excess observations, and averages realized dollar profits. Take sorted means at zero-based indices 125 and 4874. This measures sensitivity to local trade clustering, without rerunning dynamic sizing or correcting for prior strategy selection. It is not a forecast.

## Findings and residual risk

| Finding | Offline disposition | Remaining evidence |
| --- | --- | --- |
| P0-01 | Entry-bar stop, target and collision tests pass. | OHLC cannot reveal intrabar order. |
| P0-02 | No retroactive fills in replay. Both engines and all four playbooks covered. | Repeat on new data when the execution loop changes. |
| P0-03 | Adverse open, favorable gap and directional cost tests pass. | Validate costs against real quotes. |
| P0-04 | Linear conversion, cent, lot and margin fixtures pass. Partial verification. | Reconcile worked examples with broker statements and point-in-time cross rates. The original gold replay assumes continuous units. |
| P0-06 | Non-overlap, causal history, net return, closed trades and expectancy checks pass. | Three folds give limited evidence. |
| P0-07 | Discovery-only ranking, missing holdout denial and separately saved discovery replay verified. | Repeated runs can reuse a period. A reviewer must attest that the final dataset is untouched. No independent profitability claim. |
| P0-10 | Explicit unit conversion, step, account-currency loss and margin denial pass with a mock terminal. | Verify real contract, step and margin schedules for each account. |
| P0-11 | Unapproved scanner and agent paths denied. Changing any of four approval dimensions invalidates the fingerprint. | No live approvals issued. Evidence records are trusted deployment inputs. |
| P0-12 | Missing CSRF tokens and risk bypass rejected. Manual and chat denials reach no broker. | Browser-to-deployed-origin cookie behavior still needs deployment testing. |
| P0-13 | Pending, partial, duplicate, close attribution, restart and protection fixtures pass. Partial verification. | Verify disconnects, price changes, account switching and partial deals in broker sandboxes. Unattributed fills and missing close IDs require manual reconciliation. No claim of distributed exactly-once execution. |

P1 items and independent profitability remain outside this round. Reserve an unseen, timestamped forward interval before the next experiment. Freeze the configuration, cost data and contract snapshot before looking at outcomes. Do not reuse this gold interval as a holdout.

## Verification results

| Local check | Outcome |
| --- | --- |
| Focused P0 and research gates | 22 passed, included in the full suite |
| Django backend | 209 passed in 136.210 seconds |
| Django check and migration drift | No issues or missing migrations |
| Frontend | 6 passed, TypeScript check and Vite build passed |

These checks used Python 3.13 on Windows and Node 22. The hosted Linux workflow was not run. The sandbox blocked external provider reads, and some existing tests logged calendar fallbacks, missing static files and a transient SQLite bot lock. Broker-specific acceptance probes used mocks. Vite warned about bundle size. None of these tests establishes live execution quality.

## Reproduction

From the repository root on Windows, with the project dependencies installed, run the following. No migration was applied to the operator’s database.

```powershell
.\.venv\Scripts\python.exe backend/manage.py check
.\.venv\Scripts\python.exe backend/manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe backend/manage.py test platform_api.tests.test_p0 platform_api.tests.test_research_audit_gates
.\.venv\Scripts\python.exe backend/manage.py test platform_api.tests
cmd /c npm run lint --workspace @tradeflow/web
cmd /c npm run test --workspace @tradeflow/web
cmd /c npm run build --workspace @tradeflow/web
```

The input fixture stays local at `.tmp/XAUUSD-1h-fce82a69240e.json`. Its canonical JSON SHA-256 is `fce82a69240e17ba683363e6faee42b1fb832b1ae7b5193522029ab5a4b99fd2`. The [replay script](../scripts/replay_p0.py) rejects mismatched input. The old backend below is a local Python-only extraction of the two backend packages from git archive 677bb3f. Another checkout needs that extraction and an authorized copy of the same data.

```powershell
.\.venv\Scripts\python.exe scripts/replay_p0.py --backend .tmp/p0-baseline/backend > .tmp/replay0.jsonl
.\.venv\Scripts\python.exe scripts/replay_p0.py > .tmp/replay1.jsonl
.\.venv\Scripts\python.exe scripts/replay_p0.py --stress > .tmp/replay2.jsonl
```

Each output has two lines, off then on. Each contains settings, metrics, fold results and the ordered trade ledger. Ledger fingerprints use the first 12 hex digits of SHA-256 over Python json.dumps(ledger, sort_keys=True) encoded as UTF-8.

| Output | Off | On |
| --- | --- | --- |
| Original | 15590b302042 | c9fb76fb3089 |
| Corrected | 0b321b96f7c7 | 4099cb551e00 |
| Stress | 18170b0412f6 | c4284f477a66 |
