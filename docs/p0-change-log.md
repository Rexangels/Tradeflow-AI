# P0 change log

## 2026-12-26

The [original review](https://github.com/Rexangels/Tradeflow-AI/blob/6de4967/docs/QUANTITATIVE_ENGINEERING_AUDIT_2026-12-26.md) examined 677bb3f. This round started at c7db52f. Implementation commit 334d1d5 contains the code, migration, regression tests and replay script. Finding numbers follow the original table, including gaps. See the [second audit](p0-second-audit.md) for results.

All paths below are relative to backend/platform_api unless stated otherwise. Each row has a corresponding test prefix in [test_p0.py](../backend/platform_api/tests/test_p0.py).

| ID | Decision and location | Reason and regression evidence |
| --- | --- | --- |
| P0-01 | Both simulators enter before checking brackets in services/backtests.py and strategy_screener.py. | A new position faces risk immediately. Mirror a stop and a target on the entry candle for buys and sells. |
| P0-02 | Each execution bar has one entry phase. A position carried into the bar consumes its opening opportunity. | A later exit cannot create an earlier fill. Force a repeating signal in each of the four playbooks and the trend engine. |
| P0-03 | services/fills.py applies opening gaps before intrabar extremes. Stop gaps take the adverse open. Target gaps are capped at the target. Both include directional half-spread and slippage. | Prevent favorable imaginary stop fills. Tests include adverse gaps, favorable gaps, and ambiguous bars. These are midpoint assumptions. Stop wins if the intrabar path is unknown. |
| P0-04 | Linear P&L uses base units times price movement times quote-to-account rate. Size, fees, marks, exits and benchmark use converted values. | A yen result is not a dollar amount. USD/JPY uses reciprocal price. EUR/GBP needs a time-aligned GBPUSD value in each relevant bar’s conversionRates. USC uses 100 account units per dollar. Gold and BTC fixtures cover contract size and denomination. |
| P0-06 | _calculate_walk_forward scores only after historical warm-up, with disjoint test intervals aligned to the most recent data. | A strategy losing less than its benchmark could pass. Require three folds, 40 closed trades, positive net expectancy, positive average absolute and excess returns, at least half profitable folds and 60% benchmark wins. |
| P0-07 | Screener ranks on 60% discovery and tests at most one winner per symbol on 40%. The edge command reserves the last 20% and requires --frozen-breakeven on or off before scoring it. | Avoid selecting on the answer. The API cannot promote an arbitrary symbol list. Tests alter holdout outcomes and check ranking, config hash and snapshot separation. |
| P0-10 | RiskManager works in base units. Explicit lots convert with the native contract. MT5 checks step, margin, account, rounded prices and native stop loss before submission, then rechecks risk on the fill. | Amount and price thresholds cannot identify units or asset class. Tests cover a 100-unit contract, insufficient margin, excess loss, partial execution and the lot floor. |
| P0-11 | services/approval.py requires an exact fingerprint of version, instrument, timeframe and runtime configuration. Agent and scanner routes require a matching unused signal. | A profitable result on different parameters cannot authorize an order. Tests mutate each dimension and reject unmatched routing. |
| P0-12 | Use DRF session CSRF checks, protect login, fetch a masked token for web mutations, reject bypass requests and require risk approval for chat and manual orders. | User input cannot grant risk approval. Test missing tokens, a valid token with a forbidden flag, and independent risk denial. |
| P0-13 | TradeLog stores a unique intent before the broker call. services/lifecycle.py applies cumulative fills, independent bracket readback and attributable close events. reconcile_orders reads broker state without resubmission. | Submission can time out or partially fill. Tests restart reconciliation, replay duplicate events, verify stops, reject ambiguous closes and isolate account identities. |

### Operating changes

- Apply migration 0010_order_intent before starting updated workers. It adds a nullable unique intent key and expands AISignal.timeframe for multi-timeframe labels. Existing rows have no key. Review legacy positions against their broker records before resuming.
- Automatic approvals default to empty. Deployment reviewers own TRADEFLOW_APPROVALS in Django settings. Each key binds the exact live configuration. The record must contain the same frozenHash, a report reference, independent and costsVerified flags, a passing walkForward result and qualified holdout statistics. No report automatically grants permission.
- A screen needs 40 closed trades per assessed sample, observed losses, positive expectancy, profit factor at least 1.25 and drawdown at most 15%. These policy floors extend the previous 40-trade minimum. They do not establish statistical significance. Repeatedly inspecting the same dates invalidates independence. Reserve new dates for each final decision.
- The trend simulator accepts accountCurrency and an optional instrumentContract with contractSize, tickSize, minLots, maxLots, lotStep and marginRate. Omission uses continuous base units and a notional cap. Linear contracts only. The legacy spot simulator requires matching quote and account denomination.
- Manual API orders require an Idempotency-Key, CSRF header, stop and target. Reuse the same key for the same intent. The default quantity_unit is units. Only explicit lots use MT5 lot semantics. Open-ended chat selections cannot route without an approved signal.
- Run python manage.py reconcile_orders from backend after a restart or an ambiguous response. A nonzero exit means review is required. Do not retry an uncertain order. Compare the ticket, account, order, filled quantity, price and active protection at the broker. Recovered MT5 fills stay quarantined until verified. Unresolved states block new entries.
- A request for a partial MT5 close previously risked closing the entire position. This operation is rejected. Manage partial MT5 exits and Alpaca protection replacements at the broker until those operations can be verified. Alpaca close requests preserve existing protective legs and can be rejected if shares are reserved. Review remaining protection after partial fills.
- The calendar and scanner tests now supply controlled event, session and policy fixtures so weekends and local policy files cannot change expected results.

### How to extend this record

Append a dated entry with finding ID, observed failure, changed function, decision and alternatives, test name, revision, input fingerprint, result, residual risk and rollout or rollback steps. Keep earlier results intact. Link a new report for every verification round. On rollback pause routing first, retain the intent history and reconcile outstanding positions before changing workers.

## 2026-12-26 to 2026-12-27 broker verification follow-up

GitHub main advanced to 49757cf before verification. Alpaca returned ACTIVE from the fixed paper endpoint. The initial MT5 demo attempt required a separate portable terminal, matching trial login and native demo trade mode. No live fallback is permitted.

- The configured Exness trial rejected authentication. The first attempt stopped before account queries or orders. The normal terminal profile was left alone.

- Alpaca paper accepted a one-share $1 DAY limit bracket. Both child orders were held, the parent was recovered by client ID, then cancelled with no fill. Final paper positions and open orders were zero. A separate in-memory replay matched confirmed price and quantity for 294 paper fills. The history lacked protective leg evidence, so no replayed fill was marked protected.
- The operator authorized the existing real cent session for subsequent checks. Only historical reconciliation, quotes and calculations were used on that account. MT5 reported real mode, USC and automation disabled. The first USDJPY probe revealed a 100-fold overstatement from assuming a standard contract payout in dollars before applying the cent multiplier.

### P0-04 and P0-10 contract correction

The broker’s nominal contract size and the number of economic base units per lot differed by 100 on this particular USC account. The old simulation multiplied a nominal contract by the USD-to-USC conversion without adjusting the contract. Added instrumentContract.payoutScale to the serializer and effective_contract_size in services/fills.py. The simulator requires an explicit scale for USC. The observed cent contract uses 0.01. Standard contracts retain 1. Currency conversion still maps one actual dollar to 100 cents. Never infer a broker’s contract economics from its account label alone.

The new offline regression test test_p04_usc_nominal_contract_vs_broker_losses checks five observed examples and their lot grids. The existing production MT5 route still converts approved units using the nominal contract. It may undersize or reject an otherwise valid order. Correcting that conversion could increase routed lots by a factor of 100. It was deliberately left unchanged in this verification round. Keep automatic approvals empty pending a separate demo execution review.

### P0-13 broker evidence

The paper adapter recovered and cancelled a bracket, and 14 completed MT5 positions matched historical profit, fees and exit price. None included partial deals. Preserve the mocked tests and obtain controlled demo evidence for partial execution, disconnection, restart and protection after fills. The [broker evidence table](p0-second-audit.md#broker-observations) records the limits.

The scripts use isolated Django databases. scripts/demo_verify.py defaults to no action and only --paper-cancel-test submits a simulated order at the fixed paper endpoint. --paper replays history. --mt5 requires an authenticated, isolated USD demo terminal. scripts/verify_cent_readonly.py uses the existing USC terminal with automation disabled. It reads historical deals, temporarily subscribes to quotes and restores visibility. No broker data files, keys, account numbers or login details are committed.

### Regression run on 27 December

Local revision 4bfe2bf passed all 210 Django tests in 310.038 seconds. Django system checks passed. Provider requests were blocked in the isolated suite and a transient SQLite lock was logged. The broker observations above came from separate authenticated probes. No frontend files changed. GitHub main was verified at 49757cf before and after the probes. The follow-up stays on the local review branch.

## 2026-12-27 MT5 demo follow-up

GitHub main and local main reached 625a34ca834da7a44c3d48a4676fbd5f278edb2e before verification. The operator opened an Exness USD demo. Native MT5 mode confirmed DEMO, zero positions and zero orders at preflight. [Exness account rules](https://get.exness.help/hc/en-us/articles/4408633634322-How-to-create-trading-accounts) exclude Standard Cent demos. Treat this session as USD-only evidence. Keep USC playback separate. No real-money orders or account switching are authorized for this round.

### P0-13 demo execution and tracking correction

SOLUSDm preflight returned 10017 (trade disabled). No SOL order was sent. BTCUSDm accepted a short comment but the Python bridge returned −2 for a 30-character comment before transmission. The app previously supplied 31 characters. The demo probe used 24. The adapter now emits at most 24, journals the exact value and preserves the old 31-character lookup for pre-existing intents. The full database idempotency key remains unchanged.

One protected BTCUSDm buy was sent through the MT5 adapter on the confirmed USD demo after the operator enabled Algo Trading. A guard checked the server, account, native demo status, flat account, minimum volume and stop risk immediately before submission. Broker order_check returned zero. Requested and filled volume were 0.01 lot. Fill 49262.93, confirmed SL 49243.21, TP 49307.21, native post-fill stop risk $0.20 and margin $0.25. A deliberately unacknowledged in-memory journal intent recovered the correct ticket by comment, account, magic number and symbol. It stayed quarantined as unprotected until reconciliation, even though the independent readback confirmed both protective levels. The exact-ticket close filled at 49256.53. Broker history and the journal recorded a $0.06 demo loss and zero fees. Zero positions and zero orders remained.

The probe used the real adapter and an isolated Django database with a guarded terminal binding. It did not restart a worker, simulate a network outage, trigger an emergency exit or cause a broker partial fill. Do not claim those scenarios as broker-proven. No real funds were involved.

### P0-10 USD demo versus modeled USC

Added the read-only --compare-usd-demo option to scripts/demo_verify.py. It requires the selected Trial10 USD demo and checks the 0.01 grid, nominal contract, native profit, margin and preflight on five symbols. It never sends orders. It also models the observed cent payout at scale 0.01. Record both stop and current-bid conversion results for USDJPY because Trial10 and the prior USC probe used different valuation bases. No live sizing or credentials changed. The native USD results cannot establish cent routing correctness.

Tests passed for 28 cases across test_p0, test_mt5_risk_safety and test_phase3_mt5_adapter. The first extended recovery test omitted prior positions from its mocked terminal, creating a false history lookup. The corrected fixture retains all active positions across recovery attempts. Legacy and current comment formats both pass. Read-only order_check returned error −2 for 31 characters and zero for 24. Keep the exact broker comment in each journal entry when changing formats in future.

## 2026-12-27 | Trial10 recovery and exit checks

Remote main matched d42b835 before testing. Trial10 USD demo preflight showed zero positions and orders. Use an isolated journal and retain broker stops during fault injection. Count only a broker partial execution as evidence of a native partial fill.

After a Python IPC disconnect and reattach, the submitting intent recovered its original ticket in quarantine. The 0.02 BTCUSDm entry filled fully. Two 0.01 exits reconciled to -0.12 USD, but the journal still showed 0.02 between exits despite 0.01 remaining with SL and TP. The first emergency probe did not sustain the simulated fault. Cleanup closed the position and confirmed zero positions and orders.

Sync now reduces journal units on a smaller positive broker volume for the matching account, mode, ticket and symbol. Preserve original broker_volume for attribution and record remaining_volume on reduction. Conditional updates protect concurrent closes. Extended regressions cover repeats, stale larger snapshots and automatic ticket closure after a simulated partial fill with missing stop readback.

- Emergency retest hid SL in the application readback only after checking the real bracket. The automatic 0.01 BTCUSDm close succeeded and history showed -0.06 USD.
- After the fix, the 0.02 reconnect retest showed 0.01 in both systems after one exit, with both protections intact. Two exits at 49357.10 reconciled to -0.14 USD. All 28 focused tests passed.
- Native partial fill remains unverified. All test sends returned 10009. The 24-hour history had 12 trade orders with one deal each and no partial order state. Retcode 10010 has simulated coverage only.
- Four demo entries including the cleanup probe reduced the demo balance from 49.94 to 49.58 USD. Independent final check showed zero positions and pending orders.

## 2026-12-27 | Demo hardening after 68ff15a

Confirmed remote main before changes. Trial10 preflight was USD demo and flat. Use native account mode, recheck identity before sending, quarantine lost acknowledgements and block new real USC entries while cent sizing lacks native evidence. Exit handling remains available. Test HTTPS origin checks with an isolated Django client.

### Worker interruption

The disposable submission worker exited abruptly after a protected 0.01 BTCUSDm fill (10009) and before persisting the acknowledgement. A fresh Python process reopened the temporary SQLite journal, checked the original stop and target, and ran production reconciliation twice. It matched one ticket and kept it unprotected pending independent risk review. The supervisor closed that ticket. Journal P&L was -0.08 USD and a separate terminal read showed 49.50 USD with zero positions and orders. MT5 and its network remained online. No application-wide restart or broker outage is claimed.

### Cent sizing, precision and close ownership

- P0-10. Headway-Demo supplied native USC evidence. For USD-profit linear contracts, require a positive tick loss in USC matching nominal size times tick size. Convert nominal units per lot to economic units by dividing by 100 for risk approval and journal quantities. Keep nominal metadata for the terminal contract comparison. Reject mismatched tick values, unsupported profit currencies and live USC entries. No existing journals were rewritten.
- P0-04. A -0.60 USC deal was rounded to -0.01 USD. Preserve four decimals for converted USC gains and costs. Missing account currency now prevents close attribution. Keep gross P&L and fees separate so downstream reports deduct fees once.
- P0-13. Bind close requests to account, server and native mode. A pending close cannot be submitted again through the journal. Ambiguous outcomes remain in reconciliation. Terminal errors are never grounds for a blind resubmission.
- P0-12. Added an HTTPS origin test with valid CSRF token, secure cookie flags and a mocked router. The deployed site still needs its own check.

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

### P0-13 | Automatic journal recovery

- Both Django entry points now call `services/startup.py` after application initialization. Use a transaction and a reader with login fallback disabled. Match the server and account, then compare the final ticket set, direction, symbol, protection and economic quantity. Never retry submissions. Keep unattributed or unverified positions quarantined.
- Guard the desktop resume flag and the heartbeat-driven status path. An incomplete MT5 snapshot also downgrades automatic scanning to alerts. The API remains available for manual review.
- `scripts/verify_headway_startup.py` reconstructs the recorded close in temporary SQLite. The first fixture had a creation time later than the trade. Restoring the recorded entry chronology using the observed two-hour server offset allowed exact close-time checks. The offset applies only to that fixture.

### P1-05 | Replay changes

| Finding | Implementation | Reason |
| --- | --- | --- |
| 05a | Legacy EMA and mean-reversion signals execute at the next open. Liquidate remaining exposure at the final close with costs. | A completed close was unavailable for a simultaneous decision and fill. |
| 05a | Excursions use full ranges only on surviving bars. On an exit bar retain the opening and executed price, with bar timestamps. | OHLC cannot establish whether another extreme preceded the exit. This is a conservative estimate. |
| 05b | Use complete clock-aligned groups and reject missing components. The optional sessionOffsetMinutes sets a fixed boundary offset. Pass completed bars and historical execution quotes to the scanner's swing rules. | Avoid drifting buckets, accidental live price calls, and early proxy trades in multi-timeframe replay. |
| 05c | Share cost and excursion helpers. Use the last completed MT5 spread as an estimate for the next open, respect bid-chart pricing, and allow per-bar feeRate, slippageRate and signed longFinancingPerUnit or shortFinancingPerUnit in account currency. | Avoid future spread leakage and account for carry on positions held across the bar boundary. |
| 05c | Replace hardcoded 2x and 50x screener exposure with the trend replay's 95% capital default and optional contract grid. Report terminal exits and failed signals. | Explicit exposure limits and failed-signal checks prevent misleading comparisons. |

Regression fixtures are in `backend/platform_api/tests/test_startup_replay.py`. Previously published rankings and performance reports predate these assumptions and need fresh runs before reuse.

### Final regression evidence

The full backend suite passed 229 tests and Django reported no system check issues. All 6 frontend tests passed. Network-restricted tests logged unavailable external data and transient SQLite locks. These runs do not verify external service availability. The four read-only automatic startup checks passed again with the final safeguards. Headway-Demo USC was the only terminal used for broker verification. No new orders were sent.

## P1-17a/b after b4df7f2

Verified GitHub main at b4df7f2. Headway-Demo USC was flat. Its native BTCUSD tick clock was approximately 7200 seconds ahead of UTC. Keep the reported timestamp, normalize using a server-specific offset and avoid inferring freshness by subtracting the observed age. No broker orders are required.

### Headway read-only data verification

`scripts/verify_headway_data.py` read BTCUSD bid 49652.47 and ask 49712.47 at 2026-12-27 10:13:34.277 UTC. It verified the exact MT5 server and instrument cache partition, prior-bar spread and fresh two-bar routing window without sending an order. Two captures of [2026-12-26 10:00 UTC, 2026-12-27 10:00 UTC) reused one temporary 96-bar M15 snapshot with zero unexpected gaps. SHA-256 was `034be102563a1ab942e2738c56e39837c53515d238ce91cb6f131e610fa42373`. Zero positions and pending orders. The snapshot was disposable.

### P1-17a | Quote and cache identity

- Migration `0011_market_cache_feed` adds a feed key to cache uniqueness. Existing payloads remain in a legacy partition. New keys bind the provider, server or feed, and exact native instrument. Synthetic display data has a separate partition. A provider-pinned request cannot substitute another source. Reject conflicting identity even on a cache hit.
- Order routing requires two current consecutive completed one-minute bars, the selected broker's native two-sided quote, matching symbol and venue, positive finite bid and ask, and a non-crossed market. Reject quotes older than 15 seconds or more than two seconds ahead. Recheck after risk review and validate the MT5 tick before submission. Keep the observed quote in the execution audit. Only display requests can use a labeled candle estimate.
- Preserve source timestamps, spread points, point size and bid-chart metadata. Use the prior completed bar's spread estimate in replay. Preserve stablecoin quote currencies rather than rewriting them to USD.
- The December Headway demo clock uses a measured +7200 seconds. Set `MT5_UTC_OFFSET_SECONDS_HEADWAY_DEMO` for a different verified server clock. Other servers default to UTC. This is a fixed offset, without historical daylight-saving rules.

### P1-17b | Completed data and reproducibility

- Alpaca requests pin the time bounds, feed and exact instrument, follow page tokens, reject loops and conflicting duplicates, filter incomplete bars and return chronological results. FX pairs cannot be sent to the crypto endpoint.
- The same OHLCV validator now covers backtests, screener, provider payloads, cache and snapshots. Reject mixed feeds, naive or conflicting times, malformed prices and invalid costs. Keep unknown or caller-supplied history exploratory. Require verified identity, complete intervals and current data for promotion on fresh scans.
- The `capture_market_range` management command accepts owner ID, provider, symbol, timeframe and explicit timezone-aware start and end arguments. It persists a complete half-open interval of up to 50,000 bars. Unexpected gaps or missing boundary bars abort the capture. Historical snapshots remain distinct from current routing evidence.
- Apply `python backend/manage.py migrate` before starting the updated backend on a persistent database. Verification used only disposable databases.

### P1-17a/b regression results

All 240 Django tests passed in 194.666 seconds and all 6 Vitest tests passed. Django system checks reported no issues. The backend logged blocked external requests and calendar fallback warnings. These results cover offline behavior. External service availability remains unverified.
