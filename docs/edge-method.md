# TradeFlow monthly evidence filter

The [results](edge-monthly.md) cover seven MT5 pairs from January through 23 December 2026. Each row is a separate breakdown. Overlapping rows cannot be summed. One R equals initial stop distance. The totals compare equal-risk trades and do not model account compounding or simultaneous exposure.

## Selection

Starting in May, each strategy uses its own earlier unfiltered simulated trades, including trades it would have skipped. Each pair and broker-time window must have at least 20 trades, three profitable months, a profit factor above 1.25 and a positive total after removing its best month. All criteria use reported spreads plus one pip of friction. Normal results use spreads plus 0.2 pip. These thresholds were chosen for this analysis. Earlier experiments already examined these dates, so forward testing on new data is still needed.

The full gate additionally applies the same test to the volatility and trend group across pairs. Low and high indicate the bottom and top quartiles of completed H4 ATR over 100 bars. Wide means an absolute EMA20 to EMA50 gap of at least 1.8 ATR. The alternative excluding high volatility was exploratory after viewing the breakdown. Hours are MT5 bar times, end exclusive. The simulator closes positions and resets state monthly, explaining differences from the previous longer-window replay. It inherits the [entry replay limitations](entry-replay-2026-12-23.md), including approximate execution and no historical news or portfolio gates.

## Scanner check

The current swing pair/session filter first admitted USD/CAD from 15:00 to 19:00 in September, adding EUR/USD in that window in December. Direct replay through the scanner check returned 17 wins in 34 trades, profit factor 1.391 and +6.70R. September contributed +6.92R, October −4.37R, November +1.08R and December +3.06R. Excluding September leaves about −0.22R. Do not interpret the backtest as evidence of stable profits.

Run scripts/replay_entries.py --prepare with the repository Python environment and local MT5 files, then scripts/replay_edge.py --refresh. Refresh after any input or scoring change. The latter writes the results and .tmp/entry-policy.json. This replay is specific to 2026. It does not create future approvals.

The optional scan_markets check uses TRADEFLOW_EDGE_POLICY pointing to the JSON file and TRADEFLOW_MT5_UTC_HOURS matching the broker clock. Leave the policy unset for existing behavior. When configured it blocks automated scan entries without a matching month, pair, window and fresh completed MT5 bar. Intraday scans have no validated policy and are blocked too. The filter has no control over manual orders or other execution paths. No live settings were changed.
