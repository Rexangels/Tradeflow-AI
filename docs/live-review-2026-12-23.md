# TradeFlow live review, 23 December 2026

The active local journal contained 13 closed MT5 live trades from 14–21 December and two entries marked open. This review excludes demo results and unrealized P&L. Amounts use TradeFlow's recorded dollar conversion and rounding. All 13 rows recorded verified initial broker protection.

| Closed sample | Wins | Flat | Losses | Net after recorded fees |
| --- | ---: | ---: | ---: | ---: |
| All live | 2 | 1 | 10 | −$0.22 |
| Signal score 94 | 2 | 1 | 7 | −$0.14 |
| GBP/JPY and EUR/JPY shorts | 0 | 0 | 6 | −$0.20 |
| Entries on 15 December | 1 | 0 | 7 | −$0.23 |

These groups overlap. Total gains were $0.06 against $0.28 in losses. Twelve trades exited via stops, including one positive and one flat exit. Only one reached its profit target. A signal score measures agreement across indicators. It has no demonstrated mapping to win probability here.

## Why the old peak readings are unreliable

- Eleven close times were later than the journal update that recorded the close. On 21 December the GBP/USD terminal log shows entry at 10:44 and exit at 11:52 local time, about 67 minutes apart. Journal timestamps implied 187 minutes. GBP/JPY showed the same two-hour difference.
- The former peak calculation could include hours outside the trade and substituted up to 24 prior bars when no matching bars existed. Four losers were marked as having gained at least their initial risk. Those readings cannot establish that an executable exit was missed.
- The launcher log also shows five failed position checks during MT5 connection errors. There is insufficient timing evidence to attribute any specific loss to those failures.

## Validation before changing strategy

Run `python backend/manage.py audit_demo_journal --mode mt5_live` for a read-only breakdown. Use `--mode mt5_demo` separately for the existing 50-trade demo gate. Do not pool old hourly peaks with new position samples. Guardian samples capture observed prices and can miss moves between checks. Trades already in progress at rollout lack earlier samples.

For a prospective demo comparison, keep entries and initial risk identical. Compare the old and updated stop behavior using the same time-ordered broker quotes, including spread, commission, slippage and rejected changes. Track net expectancy, drawdown, how often a positive excursion ends negative, and how much upside earlier stops forgo. Keep a later period separate for validation. The small, clustered live sample cannot justify excluding a pair or tuning an exit threshold.
