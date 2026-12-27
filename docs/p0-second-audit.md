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

## 2026-12-26 to 2026-12-27 broker verification follow-up

GitHub main advanced to 49757cf before verification. Alpaca returned ACTIVE from the fixed paper endpoint. The initial MT5 demo attempt required a separate portable terminal, matching trial login and native demo trade mode. No live fallback is permitted.

- The configured Exness trial rejected authentication. The first attempt stopped before account queries or orders. The normal terminal profile was left alone.

- Alpaca paper accepted a one-share $1 DAY limit bracket. Both child orders were held, the parent was recovered by client ID, then cancelled with no fill. Final paper positions and open orders were zero. A separate in-memory replay matched confirmed price and quantity for 294 paper fills. The history lacked protective leg evidence, so no replayed fill was marked protected.
- The operator authorized the existing real cent session for subsequent checks. Only historical reconciliation, quotes and calculations were used on that account. MT5 reported real mode, USC and automation disabled. The first USDJPY probe revealed a 100-fold overstatement from assuming a standard contract payout in dollars before applying the cent multiplier.

### Broker observations

All five symbols reported a minimum and step of 0.01 lot. The table uses the corrected comparison run. Loss and margin are in USC, not dollars. The simulated stop is roughly 1% below the observed ask. Quotes were broker snapshots, including stale weekend quotes. No stop was placed. The BTC quote moved between calibration and replay.

| Instrument | Nominal units/lot | Effective units/lot | Ask → test stop | MT5 loss at 0.01 | Replay loss | Margin 0.01 / 0.02 |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| USDJPY | 100000 | 1000 | 162.053 → 160.432 | −10.10 | −10.1040 | 2.00 / 4.00 |
| EURGBP | 100000 | 1000 | 0.83808 → 0.82970 | −10.72 | −10.7192 | 2.14 / 4.28 |
| XAUUSD | 100 | 1 | 3638.27 → 3601.89 | −36.38 | −36.3800 | 7.28 / 14.55 |
| BTCUSD | 1 | 0.01 | 49353.00 → 48859.47 | −4.94 | −4.9353 | 1.48 / 2.96 |
| EURUSD | 100000 | 1000 | 1.07087 → 1.06016 | −10.71 | −10.7100 | 2.14 / 4.28 |

For EURGBP the rate was GBPUSD ask 1.27914. The original USDJPY estimate was −1010.3969 USC. Multiplying the nominal contract by 0.01 before calculating base units matched all five broker losses within 0.005 USC. This verifies a payout convention on the observed account, not a universal rule for cent accounts. The margin values come from MT5 order_calc_margin. The probe checked monotonicity at twice the minimum lot. It did not verify an independent dynamic margin model or submit a real order.

### Reconciliation and disposition

- **P0-04 – verified for the sampled account and cases.** The broker returned 15 position groups in 180 days of history. For 14 complete positions the journal matched aggregated realized P&L, recorded costs and volume-weighted exit prices. Independently recomputing gross P&L from fills matched all 14 within 0.011 USC, including six JPY cross trades using the last non-future USDJPY tick within 15 seconds of exit. One incomplete group was excluded. The existing USD gold replay is unchanged.
- **P0-10 – partial.** The verified lot grid, tick economics and native margin probes exposed a real difference between nominal and economic units. The replay correction is isolated from live sizing. The routing service still uses nominal size. Do not approve automatic USC execution. Verify any future routing correction on a functioning cent demo, including the maximum approved risk after final rounding.
- **P0-13 – partial.** All 14 completed positions recorded initial stop and target on their entry orders. One position was open with both protections during inspection. No live positions, protective levels or orders were changed. There were no real split entries or exits. A paper order acceptance, lookup and cancellation and 294 paper fill reconstructions passed. Held child orders are not proof of protection after a fill. The in-memory paper check exercised the client and lifecycle helpers, not a full worker restart. MT5 demo submission, partial fills, recovery after disconnect and post-fill emergency close remain unverified at broker level.

MT5 quote visibility was restored for EURGBP, XAUUSD and BTCUSD. The temporary read-only terminal was closed. The original trial login failure remains unresolved. No real order was sent and no automatic approval was issued. Historical P&L verification does not establish future profitability.

### Regression run on 27 December

Local revision 4bfe2bf passed all 210 Django tests in 310.038 seconds. Django system checks passed. Provider requests were blocked in the isolated suite and a transient SQLite lock was logged. The broker observations above came from separate authenticated probes. No frontend files changed. GitHub main was verified at 49757cf before and after the probes. The follow-up stays on the local review branch.

## 2026-12-27 MT5 demo follow-up

GitHub main and local main reached 625a34ca834da7a44c3d48a4676fbd5f278edb2e before verification. The operator opened an Exness USD demo. Native MT5 mode confirmed DEMO, zero positions and zero orders at preflight. [Exness account rules](https://get.exness.help/hc/en-us/articles/4408633634322-How-to-create-trading-accounts) exclude Standard Cent demos. Treat this session as USD-only evidence. Keep USC playback separate. No real-money orders or account switching are authorized for this round.

### P0-13 demo execution and tracking correction

SOLUSDm preflight returned 10017 (trade disabled). No SOL order was sent. BTCUSDm accepted a short comment but the Python bridge returned −2 for a 30-character comment before transmission. The app previously supplied 31 characters. The demo probe used 24. The adapter now emits at most 24, journals the exact value and preserves the old 31-character lookup for pre-existing intents. The full database idempotency key remains unchanged.

One protected BTCUSDm buy was sent through the MT5 adapter on the confirmed USD demo after the operator enabled Algo Trading. A guard checked the server, account, native demo status, flat account, minimum volume and stop risk immediately before submission. Broker order_check returned zero. Requested and filled volume were 0.01 lot. Fill 49262.93, confirmed SL 49243.21, TP 49307.21, native post-fill stop risk $0.20 and margin $0.25. A deliberately unacknowledged in-memory journal intent recovered the correct ticket by comment, account, magic number and symbol. It stayed quarantined as unprotected until reconciliation, even though the independent readback confirmed both protective levels. The exact-ticket close filled at 49256.53. Broker history and the journal recorded a $0.06 demo loss and zero fees. Zero positions and zero orders remained.

The probe used the real adapter and an isolated Django database with a guarded terminal binding. It did not restart a worker, simulate a network outage, trigger an emergency exit or cause a broker partial fill. Do not claim those scenarios as broker-proven. No real funds were involved.

### P0-10 demo evidence and remaining limits

The read-only demo comparison rounded 0.019 lot down to 0.01. Each instrument had a minimum and step of 0.01. All five final order_check responses returned zero. This is preflight evidence only. The sole actual demo fill was the separate BTCUSDm round trip described above.

| Pair | Demo USD loss | Modeled USC at stop | Modeled USC on Trial10 basis | Demo margin USD |
| --- | ---: | ---: | ---: | ---: |
| EURUSD | −10.71 | −10.71000 | −10.71000 | 0.54 |
| USDJPY | −10.01 | −10.10277 | −10.00500 | 0.50 |
| EURGBP | −10.71 | −10.70548 | −10.70548 | 0.54 |
| XAUUSD | −36.37 | −36.36900 | −36.36900 | 1.82 |
| BTCUSD | −4.93 | −4.92900 | −4.92900 | 0.25 |

The columns have different denominations. A modeled loss of 10.71 USC is $0.1071. Matching numbers do not mean equal dollar exposure. The model uses the previous USC account’s 0.01 payout scale. USDJPY demo entry 161.972, bid 161.919 and hypothetical stop 160.352 produced a $10.01 broker loss. Additional adverse moves of 1, 2, 3 and 5 yen produced $6.18, $12.35, $18.53 and $30.88 at the current bid. Keep the original stop-rate comparison visible. EURGBP first returned zero margin before the conversion quote was loaded. A later check with GBPUSDm available returned positive margin. Keep rejecting unavailable or zero margin.

**Disposition.** P0-10 has USD demo sizing and margin evidence. Native USC execution and production cent sizing remain unverified. P0-13 has a successful protected demo fill, recovery from a missing acknowledgement and full close. Broker partial fills, actual process interruption and emergency exit remain open. Do not enable live automation. The final broker check showed zero orders and positions. The operator enabled Algo Trading for the demo and controls that switch.

Reproduce the non-submitting checks with the demo already connected and isolated from other bots. No credentials are written to the project.

```powershell
.\.venv\Scripts\python.exe scripts/demo_verify.py --compare-usd-demo
.\.venv\Scripts\python.exe backend/manage.py test platform_api.tests.test_p0 platform_api.tests.test_mt5_risk_safety platform_api.tests.test_phase3_mt5_adapter
```

All 28 focused tests passed. The complete 210-test result above belongs to the preceding revision. No second order was submitted for the comment fix. Separate preflight probes rejected 31 characters and accepted 24.

## 2026-12-27 | Trial10 recovery and exit checks

Remote main matched d42b835 before testing. Trial10 USD demo preflight showed zero positions and orders. Use an isolated journal and retain broker stops during fault injection. Count only a broker partial execution as evidence of a native partial fill.

After a Python IPC disconnect and reattach, the submitting intent recovered its original ticket in quarantine. The 0.02 BTCUSDm entry filled fully. Two 0.01 exits reconciled to -0.12 USD, but the journal still showed 0.02 between exits despite 0.01 remaining with SL and TP. The first emergency probe did not sustain the simulated fault. Cleanup closed the position and confirmed zero positions and orders.

The disconnect test dropped Python IPC after execution and withheld the acknowledgement from the journal. The terminal stayed online. Recovery matched the ticket without resubmission and retained unprotected status pending risk verification. No network outage or process restart was exercised.

- Emergency retest hid SL in the application readback only after checking the real bracket. The automatic 0.01 BTCUSDm close succeeded and history showed -0.06 USD.
- After the fix, the 0.02 reconnect retest showed 0.01 in both systems after one exit, with both protections intact. Two exits at 49357.10 reconciled to -0.14 USD. All 28 focused tests passed.
- Native partial fill remains unverified. All test sends returned 10009. The 24-hour history had 12 trade orders with one deal each and no partial order state. Retcode 10010 has simulated coverage only.
- Four demo entries including the cleanup probe reduced the demo balance from 49.94 to 49.58 USD. Independent final check showed zero positions and pending orders.

## 2026-12-27 | Demo hardening after 68ff15a

Confirmed remote main before changes. Trial10 preflight was USD demo and flat. Use native account mode, recheck identity before sending, quarantine lost acknowledgements and block new real USC entries while cent sizing lacks native evidence. Exit handling remains available. Test HTTPS origin checks with an isolated Django client.

### Worker interruption

The disposable submission worker exited abruptly after a protected 0.01 BTCUSDm fill (10009) and before persisting the acknowledgement. A fresh Python process reopened the temporary SQLite journal, checked the original stop and target, and ran production reconciliation twice. It matched one ticket and kept it unprotected pending independent risk review. The supervisor closed that ticket. Journal P&L was -0.08 USD and a separate terminal read showed 49.50 USD with zero positions and orders. MT5 and its network remained online. No application-wide restart or broker outage is claimed.

### Headway-Demo USC evidence

The user selected a native USC demo after the USD checks. The initial balance was 10000 USC with zero positions and orders. At a hypothetical 1% price drop, MT5 returned the following losses and margins in USC. FX quotes were stale and only used for calculations. Gold had no usable quote.

| Instrument | 0.01 loss | 0.01 margin | 0.02 loss | 0.02 margin |
| --- | ---: | ---: | ---: | ---: |
| BTCUSD | 4.94 | 1.48 | 9.87 | 2.96 |
| EURUSD | 10.71 | 1.07 | 21.42 | 2.14 |
| USDJPY | 10.10 | 1.00 | 20.21 | 2.00 |

One protected 0.01 BTCUSD buy at 49398.74 had SL 49098.74 and TP 50058.74. Native stop loss was 3 USC and margin 1.48 USC. Exit at 49338.74 returned -0.60 USC without fees. Both sends returned 10009. Final balance was 9999.40 USC, zero positions and zero orders. The original journal rounded the loss to -0.01 USD. A read-only replay of the same history after the precision fix returned -0.006 USD. The deal used the MT5 adapter with a fixed lot size. The revised economic sizing path is covered separately by regression tests.

### Read-only cent replay

Run `.\.venv\Scripts\python.exe scripts/verify_cent_history.py` with the same Headway-Demo history and BTCUSD quote available. The checker never sends orders. At the recorded entry and stop, a 2.99 USC budget was rejected below minimum. Budgets of 3, 5.99 and 6 USC rounded down to 0.01, 0.01 and 0.02 lots. Native calculated losses were 3, 3 and 6 USC. The 0.02 case was calculation only. Replaying the original ticket returned -0.006 USD gross and zero fees.

This evidence covers the sampled USD-profit cent contract. Do not extrapolate it to a different broker, a non-USD profit currency, or live automation.

### Current disposition after demo hardening

- P0-04 and P0-10. Fractional-cent accounting and Headway BTCUSD minimum-lot sizing verified for the recorded example. The adapter executed the trade before the sizing change. Regression and native replay verified the revised calculations separately. Live USC entries remain blocked.
- P0-12. Local HTTPS trusted and untrusted origin tests passed. A deployed browser session remains unverified without a demo staging URL.
- P0-13. Worker interruption and previously recorded emergency exit verified under controlled demo conditions. Connection reset, partial execution and account switching have mock coverage. No native 10010, broker network outage or full application restart was observed. A partial close remains in closing for reconciliation. Do not assume the remainder has been liquidated.
- Final regression run on this branch passed 213 Django tests and 6 Vitest tests. Django system checks passed. Backend logs included blocked external requests, fallback calendar data and transient test database locks. The suite does not establish external service availability. Independent review remains open.

## Headway-only follow-up after 440d022

Verified main at 440d022 before changes. Headway-Demo was flat at 9999.40 USC. The FX quotes were over 52 hours old. Restrict those instruments to read-only calculations. No changes to machine networking, live accounts or deployed services.

### P0-13 | Headway restart drill

Two independent Django WSGI processes loaded the application settings and URL configuration against a disposable SQLite journal. After a protected 0.02 BTCUSD fill (6 USC planned risk), the harness dropped the Python MT5 connection, injected a lost acknowledgement and terminated the submitting process with an uncertain row. The fresh process explicitly ran reconciliation twice. It recovered one ticket in quarantine at 0.0002 economic units. A 0.01 exit left 0.0001 units with SL and TP intact. The supervisor closed the remainder. The journal reported -0.0116 USD and a separate read confirmed 9998.24 USC, zero positions and orders.

This exercised a backend process restart with explicit reconciliation. It did not restart the user's desktop or MT5, interrupt the broker WAN, or prove automatic startup reconciliation. All three sends returned 10009. Split exits do not constitute a native partial fill.

### P0-10 | Cross-currency calculations

Use `scripts/verify_headway_cross.py` with the Headway USC demo. The read-only checker converts GBP losses using GBPUSD ask and JPY losses using inverse USDJPY bid. It checks tick economics, rounds down to the native lot step, compares the result against MT5 profit and margin calculations and restores hidden symbols. Entry and stop prices were separated by approximately 1%.

| Pair | Side | Loss at 0.01 lot (USC) | Loss at 0.02 lot (USC) |
| --- | --- | ---: | ---: |
| EURGBP | Buy | 10.72 | 21.44 |
| EURGBP | Sell | 10.69 | 21.38 |
| EURJPY | Buy | 10.71 | 21.41 |
| EURJPY | Sell | 10.69 | 21.39 |

All four cases rejected 10 USC below minimum. Budgets of 15 and 25 USC produced 0.01 and 0.02 lots with 1.07 and 2.14 USC margin. All eight calculated losses matched within 0.011 USC. Stale quotes cannot establish executable prices. Cross-currency routing stays disabled for USC.

### P1-17c | News feed failure

Removed the fabricated event schedule. Reject empty or malformed provider payloads. Keep stale real releases visible with explicit source labels. A stale schedule can warn of a known event but cannot clear a new trade. Require fresh clearance in the API as well as the risk manager, including when the provider is disabled. The dashboard shows unverified when no usable result is available and hides stale countdowns. The first upcoming event excludes past releases. This covers entry clearance only. Point-in-time news replay remains open.

### Outage and regression results

`scripts/verify_calendar_outage.py` passed across four independent WSGI starts. A local TCP feed gave clear status for an event outside the window. Stopping the listener produced connection refusal and blocked entries with both stale and empty caches. Restoring it cleared the shield. This verifies the calendar provider boundary only.

The full Django run passed 216 tests. A separate 41-test focused run passed after the final calendar API change, including its additional outage regression. All 6 frontend tests passed and TypeScript reported no errors. The full suite logged sandbox network failures and transient SQLite locks. Native broker 10010, a broker WAN interruption, automatic startup reconciliation, deployed browser checks and fresh cross-currency execution remain unverified.

## Startup and P1-05 after 2450856

Verified main at 2450856. Headway USC demo preflight was flat. WSGI and ASGI now check pending Headway demo rows during initialization. Reconcile within a database transaction using the matching login and server, without configured login fallback. Leave unresolved fills quarantined and withhold the WSGI bot resume handoff on inconsistent or unavailable state.

### P0-13 | Startup evidence

The automatic WSGI and ASGI hooks each ran twice with a temporary journal seeded from a previously closed Headway BTCUSD demo ticket. The fixture required the observed two-hour shift to restore the original broker chronology. All four fresh processes verified the expected close timestamp, closed status and -0.006 USD gross. The second start of each pair tested idempotency. No manual reconciliation command or order submission was used. Headway was flat before the read-only checks.

Open positions, ambiguous fills, account mismatch, lost connectivity and heartbeat resumption are covered by controlled fixtures. Recovery of a previously open interrupted trade was exercised in the earlier explicit drill. No new unattended trade was required. Automatic recovery is scoped to journal records tagged Headway-Demo. An unresolved match keeps automatic resume paused. No WAN interruption or native partial fill is claimed.

### P1-05 | Replay comparison

Run `scripts/verify_headway_replay.py` with the Headway USC demo connected. This read-only check uses a moving window of completed BTCUSD bars. Exact counts can change with the window.

- In the final comparison, 2,125 H1 and 531 H4 rebuilt OHLC buckets matched native bars. The smaller initial window had no eligible decisions, so the comparison was expanded to 2,048 consecutive M15 decisions.
- The scanner agreed on side, regime, macro bias, stop and target for all 2,048 historical decisions, including 111 eligible entry signals. With identical fills and prior spread estimates, both decision streams produced the same 30 simulated events (15 entries and 15 exits). The replay used a 10,000 USD research balance and continuous quantities. This was a historical comparison, with no order routing.
- The scanner and replay share the swing decision function. This tests aggregation, timestamps and execution sequencing. Independent alpha, fill quality and identical live executions remain unproven. Intrabar ordering, fixed venue offsets across DST changes, slippage and omitted financing still require data. Financing defaults to zero when the dataset supplies no charge. Timeframes without complete multi-timeframe history remain exploratory.

### Final regression evidence

The full backend suite passed 229 tests and Django reported no system check issues. All 6 frontend tests passed. Network-restricted tests logged unavailable external data and transient SQLite locks. These runs do not verify external service availability. The four read-only automatic startup checks passed again with the final safeguards. Headway-Demo USC was the only terminal used for broker verification. No new orders were sent.

## P1-17a/b after b4df7f2

Verified GitHub main at b4df7f2. Headway-Demo USC was flat. Its native BTCUSD tick clock was approximately 7200 seconds ahead of UTC. Keep the reported timestamp, normalize using a server-specific offset and avoid inferring freshness by subtracting the observed age. No broker orders are required.

### Headway read-only data verification

`scripts/verify_headway_data.py` read BTCUSD bid 49652.47 and ask 49712.47 at 2026-12-27 10:13:34.277 UTC. It verified the exact MT5 server and instrument cache partition, prior-bar spread and fresh two-bar routing window without sending an order. Two captures of [2026-12-26 10:00 UTC, 2026-12-27 10:00 UTC) reused one temporary 96-bar M15 snapshot with zero unexpected gaps. SHA-256 was `034be102563a1ab942e2738c56e39837c53515d238ce91cb6f131e610fa42373`. Zero positions and pending orders. The snapshot was disposable.

### P1-17 verification limits

The upgrade test started at migration 0010 and retained its legacy row under 0011. Two provider partitions then coexisted for the same symbol, interval and limit. A duplicate key was rejected. Django detected no pending model changes. No persistent trading database was migrated.

The FX weekend and US equity regular-hours checks are conservative weekly rules. Exchange holidays, early closes, historical changes in server offsets and venue-specific breaks require additional calendars. Unrecognized breaks can block promotion. Historical replay is still possible for exploratory analysis. No timestamps are invented to fill gaps. A broker spread summary remains an estimate of next-open cost, not a tick-by-tick execution record.

Alpaca pagination, forming bars, duplicate pages and quote parsing were exercised with offline fixtures. No Alpaca account or live MT5 trading was used for broker verification. The Headway check used a temporary database and read-only calls.

### P1-17a/b regression results

All 240 Django tests passed in 194.666 seconds and all 6 Vitest tests passed. Django system checks reported no issues. The backend logged blocked external requests and calendar fallback warnings. These results cover offline behavior. External service availability remains unverified.
