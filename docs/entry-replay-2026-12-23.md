# TradeFlow swing entry review through 23 December 2026

**Decision** Keep both challengers in observation mode. None of the three rules earned a positive aggregate return in risk units. The baseline performed better in validation.

## Original entry decisions

Two closed trades in the earlier 94 bucket had linked intraday scores of 92. The journal had independently rescored them in swing mode. The eight actual swing 94s returned −$0.13 after recorded fees. All eight reconstructed as pullback signals. Four-hour bias plus agreeing hourly and 15-minute directions earned 88 points. A pullback or breakout added six. The pullback condition already contributes to the 15-minute direction, so these are overlapping signals. The EMA proximity allowance can accept a bar without a touch. Neither a touch nor alignment guarantees continuation.

| Entry UTC | Pair | Net USD | Estimated best move in R |
|---|---|---:|---:|
| Dec 14 18:01 | USD/CHF | +0.05 | 1.96 |
| Dec 15 07:43 | GBP/JPY | −0.03 | 0.09 |
| Dec 15 09:01 | GBP/USD | +0.01 | 1.65 |
| Dec 15 09:01 | GBP/JPY | −0.03 | 1.03 |
| Dec 15 09:31 | EUR/JPY | −0.04 | 0.15 |
| Dec 15 11:31 | GBP/JPY | −0.04 | 0.54 |
| Dec 15 14:16 | EUR/USD | −0.03 | 0.00 |
| Dec 21 11:16 | GBP/JPY | −0.02 | 0.02 |

One R is the entry-to-initial-stop distance. Estimates use whole MT5 minutes inside each trade, broker time two hours ahead of UTC for these dates, and bid lows plus reported bar spread for shorts. Partial minutes, missing bars and intraminute spread changes limit precision. The five JPY losses share currency exposure and several occurred on one day. This sample cannot distinguish persistent pair weakness from a single market episode.

## Historical replay

| Rule | Jan–Aug development | Sep–Nov validation | Dec 1–23 review | Total trades | Total R | Profit factor | Stress total R |
|---|---:|---:|---:|---:|---:|---:|---:|
| Current swing | −76.63R | +17.93R | −8.32R | 1,007 | −67.03 | 0.892 | −100.59 |
| Stricter confirmation | −44.93R | +1.82R | −2.70R | 773 | −45.80 | 0.903 | −74.00 |
| Confirmed breakout | −39.59R | +0.80R | +1.79R | 665 | −37.00 | 0.910 | −57.75 |

Among 776 baseline entries scored 94, 305 won. Their combined result was −38.13R, with a 0.919 profit factor. At higher costs validation returned +8.91R, −6.04R and −5.05R respectively. December was already observed. It provides no independent validation.

The first challenger requires hourly agreement, directional four-hour EMA50 slope, a directional close, an EMA20 touch within three bars or a breakout, and limits on RSI and distance from EMA20. The second requires hourly agreement, directional slope and a close beyond the previous 20 bars. Both use the current minimum score. A rejected setup can later become eligible, so these are separate simulations.

### Scope and reproduction

Seven MT5 symbols covered EURUSD, GBPUSD, GBPJPY, EURJPY, USDCHF, USDJPY and USDCAD. Each contributed 30,000 M15, 8,500 H1 and 2,500 H4 bars, including warm-up. The replay uses the preceding 300 completed bars per timeframe and the next opening price. Entry hours are 09:00–19:00 broker time, end exclusive. Entry spread uses the previous bar, exits use the current bar spread, with 0.2 pip extra round-trip friction or 1 pip under stress. These are assumptions. Stops take priority on ambiguous bars. Protection updates on 15-minute closes. Positions close at window boundaries.

Each pair runs independently with one open trade, a spread cap and four-hour same-side stop cooldown. The replay omits historical news, portfolio limits, exact session calendars, swaps, intrabar guardian checks and broker rejects. Sums of R are equal-risk trade comparisons, not account returns. The replay represents current code, which has different stop rules from some December fills.

From the repository root run `.venv\Scripts\python.exe scripts/replay_entries.py --prepare` to refresh scores, then `.venv\Scripts\python.exe scripts/replay_entries.py --validate`. Local inputs are MT5 rate arrays in `.tmp/PAIR-TIMEFRAME.json` sorted oldest first. The replay writes individual simulated entries to `.tmp/entry-results.json`. Broker data stays local.
